import hashlib
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Max, Q
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError
from .models import Agenda, AuditoriaExpediente, ControlNumeracion, CorrelativoAnual, formatear_numero_expediente


class NumeracionNoHabilitada(APIException):
    status_code = 409
    default_detail = 'Las asignaciones estan bloqueadas hasta confirmar el correlativo con el libro fisico.'
    default_code = 'numeracion_no_habilitada'


class ConflictoRegistro(APIException):
    status_code = 409
    default_code = 'conflicto_registro'


def _lock(key):
    # El bloqueo incluye la primera solicitud del anio o referencia, aun sin fila.
    if connection.vendor == 'postgresql':
        digest = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big', signed=True)
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [digest])


def estado_numeracion():
    anio = timezone.localdate().year
    last = Agenda.objects.filter(anio=anio).aggregate(value=Max('numero'))['value']
    counter = CorrelativoAnual.objects.filter(anio=anio).first()
    ultimo = max(last or 0, counter.ultimo_numero if counter else 0)
    control = ControlNumeracion.objects.filter(pk=1).first()
    return {'anio': anio, 'ultimo_numero_base': last, 'ultimo_numero_consumido': ultimo,
            'proximo_numero': ultimo + 1,
            'proximo_numero_formateado': formatear_numero_expediente(ultimo + 1,
                settings.EXPEDIENTE_CODIGO_REPARTICION, '[LETRA]', anio),
            'habilitado': bool(control and control.habilitado)}


@transaction.atomic
def limpiar_agenda_y_reiniciar_numeracion(*, usuario, motivo):
    """Elimina todos los expedientes y reinicia los correlativos de forma auditada."""
    if not puede_confirmar_numeracion(usuario):
        raise ValueError('Se requiere un administrador local activo.')
    if not settings.AGENDA_PERMITIR_LIMPIEZA:
        raise ValueError('La limpieza esta deshabilitada en este entorno.')
    if not motivo.strip():
        raise ValueError('El motivo es obligatorio.')

    anio = timezone.localdate().year
    _lock(f'correlativo-anual:{anio}')
    control, _ = ControlNumeracion.objects.get_or_create(pk=1)
    control = ControlNumeracion.objects.select_for_update().get(pk=1)
    control.habilitado = False
    control.anio_validado = None
    control.ultimo_numero_libro = None
    control.confirmado_por = None
    control.fecha_confirmacion = None
    control.save(update_fields=['habilitado', 'anio_validado', 'ultimo_numero_libro', 'confirmado_por', 'fecha_confirmacion'])

    cantidad = Agenda.objects.count()
    anios = list(CorrelativoAnual.objects.values_list('anio', flat=True))
    if connection.vendor == 'postgresql':
        # TRUNCATE no ejecuta los triggers por fila que prohíben DELETE. Se
        # incluyen ambas tablas por la FK de auditoría y no se usa CASCADE: si
        # existe otra dependencia, PostgreSQL aborta sin borrar datos ajenos.
        with connection.cursor() as cursor:
            tablas = ', '.join(connection.ops.quote_name(model._meta.db_table)
                for model in (AuditoriaExpediente, Agenda))
            cursor.execute(f'TRUNCATE TABLE {tablas} RESTART IDENTITY')
    else:
        AuditoriaExpediente.objects.all().delete()
        Agenda.objects.all().delete()
    CorrelativoAnual.objects.all().delete()
    AuditoriaExpediente.objects.create(usuario=usuario, accion='LIMPIAR_AGENDA',
        datos={'expedientes_eliminados': cantidad, 'correlativos_eliminados': anios}, motivo=motivo.strip())
    return cantidad


def puede_confirmar_numeracion(user):
    return bool(user and user.is_active and (user.is_superuser or
        (user.rol and user.rol.estado and user.rol.descripcion == 'ADMINISTRADOR')))


@transaction.atomic
def confirmar_numeracion(*, anio, ultimo_numero_libro, usuario):
    if not puede_confirmar_numeracion(usuario):
        raise ValueError('Se requiere un administrador local activo.')
    year = timezone.localdate().year
    if anio != year:
        raise ValueError('Indicar el año actual verificado.')
    if ultimo_numero_libro is None or ultimo_numero_libro < 0:
        raise ValueError('Indicar el último número real del libro.')
    _lock(f'correlativo-anual:{year}')
    counter, _ = CorrelativoAnual.objects.get_or_create(anio=year)
    counter = CorrelativoAnual.objects.select_for_update().get(pk=year)
    last = Agenda.objects.filter(anio=year).aggregate(value=Max('numero'))['value'] or 0
    if ultimo_numero_libro < max(counter.ultimo_numero, last):
        raise ValueError('El libro informado es inferior al piso consumido. No se reutilizarán números.')
    before = counter.ultimo_numero
    counter.ultimo_numero = ultimo_numero_libro
    counter.save(update_fields=['ultimo_numero'])
    control, _ = ControlNumeracion.objects.get_or_create(pk=1)
    control.habilitado = True
    control.anio_validado = year
    control.ultimo_numero_libro = ultimo_numero_libro
    control.confirmado_por = usuario
    control.fecha_confirmacion = timezone.now()
    control.save()
    AuditoriaExpediente.objects.create(usuario=usuario, accion='CONFIRMAR_CORRELATIVO',
        datos={'anio': year, 'ultimo_anterior': before, 'ultimo_libro': ultimo_numero_libro,
               'proximo': ultimo_numero_libro + 1},
        motivo='Comparación explícita con el libro físico de Mesa de Entrada.')
    return ultimo_numero_libro + 1


def _datos_originales(registro):
    """Causante, asunto y tipo tal como se solicitaron, antes de correcciones de Mesa de Entrada."""
    datos = {'causante': registro.causante, 'asunto': registro.asunto, 'tipo': registro.tipo}
    # De la edicion mas nueva a la mas vieja: queda el primer valor de cada campo.
    for cambios in registro.auditoria.filter(accion='EDITAR_REGISTRO').order_by('-id').values_list('datos', flat=True):
        datos.update({campo: cambios[campo]['anterior'] for campo in datos if campo in cambios})
    return datos


@transaction.atomic
def crear_registro(*, causante, asunto, tipo='', letra='', usuario=None, sistema='', referencia=None, idempotencia=None):
    if sistema:
        letra = settings.EXPEDIENTE_LETRA_TRAMITES if sistema.upper() == 'TRAMITES' else ''
        if sistema.upper() == 'TRAMITES' and not tipo:
            tipo = 'Línea de Ribera'
    else:
        letra = (letra or '').strip().upper()
        tipo = 'Registro manual'
    # Orden global estable para locks multiples evita deadlocks entre referencias.
    keys = []
    if referencia: keys.append(f'referencia:{sistema}:{referencia}')
    if idempotencia: keys.append(f'idempotencia:{sistema}:{idempotencia}')
    for key in sorted(keys): _lock(key)
    lookup = Q()
    if referencia: lookup |= Q(sistema_origen=sistema, referencia_externa=referencia)
    if idempotencia: lookup |= Q(sistema_origen=sistema, referencia_idempotencia=idempotencia)
    if keys:
        matches = list(Agenda.objects.filter(lookup).order_by('id'))
        if len(matches) > 1:
            raise ConflictoRegistro('La referencia y la clave de idempotencia corresponden a expedientes distintos.')
        if matches:
            existing = matches[0]
            # Se compara con la solicitud original: corregir el causante no debe romper los reintentos.
            if (existing.referencia_externa != referencia
                or _datos_originales(existing) != {'causante': causante, 'asunto': asunto, 'tipo': tipo}):
                raise ConflictoRegistro('La solicitud repetida tiene datos distintos al expediente original.')
            return existing, False
    # Los reintentos ya asignados siguen disponibles aun si se bloquean nuevas altas.
    if not ControlNumeracion.objects.filter(pk=1, habilitado=True).exists():
        raise NumeracionNoHabilitada()
    now = timezone.now()
    anio = timezone.localtime(now).year
    _lock(f'correlativo-anual:{anio}')
    counter, _ = CorrelativoAnual.objects.get_or_create(anio=anio, defaults={'ultimo_numero': 0})
    counter = CorrelativoAnual.objects.select_for_update().get(pk=counter.pk)
    # El contador historico se inicializa en migracion/confirmacion, nunca desde MAX sin lock.
    numero = counter.ultimo_numero + 1
    codigo_reparticion = settings.EXPEDIENTE_CODIGO_REPARTICION
    registro = Agenda.objects.create(numero=numero, anio=anio, codigo_reparticion=codigo_reparticion, fecha_hora=now,
        causante=causante, asunto=asunto, tipo=tipo, letra=letra,
        origen=f'SISTEMA_{sistema}' if sistema else Agenda.ORIGEN_MANUAL,
        sistema_origen=sistema, referencia_externa=referencia, referencia_idempotencia=idempotencia,
        creado_por=usuario, created_at=now, updated_at=now)
    counter.ultimo_numero = numero
    counter.save(update_fields=['ultimo_numero'])
    AuditoriaExpediente.objects.create(registro=registro, usuario=usuario, sistema=sistema,
        accion='CREAR_REGISTRO', datos={'numero': numero, 'codigo_reparticion': codigo_reparticion, 'letra': letra,
            'anio': anio, 'numero_formateado': registro.numero_formateado, 'origen': registro.origen, 'referencia': referencia})
    return registro, True


def cargar_manual(letra='', usuario=None, causante='', asunto='', tipo='', idempotencia=None):
    return crear_registro(causante=causante, asunto=asunto, tipo=tipo, letra=letra, usuario=usuario, idempotencia=idempotencia)


def reservar_automatico(letra='', referencia_externa=None, *, sistema, causante, asunto, tipo='', idempotencia=None):
    return crear_registro(causante=causante, asunto=asunto, tipo=tipo, letra=letra,
        sistema=sistema, referencia=referencia_externa, idempotencia=idempotencia)


@transaction.atomic
def registrar_sigedoc(registro_id, usuario):
    registro = Agenda.objects.select_for_update().get(pk=registro_id)
    if registro.anulado:
        raise ConflictoRegistro('Un expediente anulado no puede marcarse como registrado en SIGEDoc.')
    if registro.estado_sigedoc == Agenda.REGISTRADO:
        return registro
    now = timezone.now()
    registro.estado_sigedoc = Agenda.REGISTRADO
    registro.fecha_registro_sigedoc = now
    registro.registrado_sigedoc_por = usuario
    registro.updated_at = now
    registro.save(update_fields=['estado_sigedoc', 'fecha_registro_sigedoc', 'registrado_sigedoc_por', 'updated_at'])
    AuditoriaExpediente.objects.create(registro=registro, usuario=usuario, accion='REGISTRAR_SIGEDOC', datos={'numero_formateado': registro.numero_formateado})
    return registro


@transaction.atomic
def anular_registro(registro_id, usuario, motivo):
    if not motivo.strip(): raise ValidationError({'motivo': 'El motivo es obligatorio.'})
    registro = Agenda.objects.select_for_update().get(pk=registro_id)
    if registro.anulado: raise ConflictoRegistro('El expediente ya esta anulado.')
    now = timezone.now()
    registro.anulado = True
    registro.anulado_por = usuario
    registro.fecha_anulacion = now
    registro.motivo_anulacion = motivo.strip()
    registro.updated_at = now
    registro.save(update_fields=['anulado', 'anulado_por', 'fecha_anulacion', 'motivo_anulacion', 'updated_at'])
    AuditoriaExpediente.objects.create(registro=registro, usuario=usuario, accion='ANULAR_REGISTRO', motivo=motivo.strip(), datos={'numero_formateado': registro.numero_formateado})
    return registro


@transaction.atomic
def editar_registro(registro_id, usuario, values):
    registro = Agenda.objects.select_for_update().get(pk=registro_id)
    if registro.anulado:
        raise ConflictoRegistro('Un expediente anulado no puede editarse.')
    changes = {}
    letra = values.get('letra', registro.letra).upper()
    if letra != registro.letra.upper():
        if registro.sistema_origen:
            # El sistema de origen ya guardo el numero completo y rechaza que cambie.
            raise ValidationError({'letra': 'La letra de un expediente reservado por otro sistema no puede cambiarse.'})
        changes['letra'] = {'anterior': registro.letra, 'nuevo': letra}
        registro.letra = letra
    for field in ('causante', 'asunto'):
        if field in values and values[field] != getattr(registro, field):
            changes[field] = {'anterior': getattr(registro, field), 'nuevo': values[field]}
            setattr(registro, field, values[field])
    if changes:
        registro.updated_at = timezone.now()
        registro.save(update_fields=[*changes, 'updated_at'])
        AuditoriaExpediente.objects.create(registro=registro, usuario=usuario, accion='EDITAR_REGISTRO', datos=changes)
    return registro
