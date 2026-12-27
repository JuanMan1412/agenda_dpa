from django.contrib import admin
from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from .models import Agenda, AuditoriaExpediente, CorrelativoAnual, ControlNumeracion
from .services import (confirmar_numeracion, estado_numeracion, puede_confirmar_numeracion,
    limpiar_agenda_y_reiniciar_numeracion)


class ConsultaAdmin(admin.ModelAdmin):
    def get_readonly_fields(self, request, obj=None): return [field.name for field in self.model._meta.fields]
    def has_add_permission(self, request): return False
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False


@admin.register(Agenda)
class AgendaAdmin(ConsultaAdmin):
    list_display = ('numero_formateado', 'fecha_hora', 'origen', 'causante', 'estado_sigedoc', 'anulado')
    list_filter = ('anio', 'origen', 'estado_sigedoc', 'anulado')
    search_fields = ('=numero', 'causante', 'asunto', 'letra', 'referencia_externa')
    ordering = ('-anio', '-numero')
    date_hierarchy = 'fecha_hora'


@admin.register(AuditoriaExpediente)
class AuditoriaAdmin(ConsultaAdmin):
    list_display = ('registro', 'accion', 'fecha_hora', 'usuario', 'sistema')
    list_filter = ('accion', 'sistema')


admin.site.register(CorrelativoAnual, ConsultaAdmin)

class ConfirmarNumeracionForm(forms.Form):
    anio = forms.IntegerField(label='Año verificado', widget=forms.HiddenInput)
    ultimo_numero_libro = forms.IntegerField(label='Último número usado en el libro físico', min_value=0,
        max_value=2147483646, help_text='Para comenzar en 15235, ingresá 15234. Si el libro aún no tiene números, ingresá 0.')
    confirmar = forms.BooleanField(label='Confirmo que comparé este número con el libro físico de Mesa de Entrada')


class LimpiarAgendaForm(forms.Form):
    motivo = forms.CharField(label='Motivo', widget=forms.Textarea(attrs={'rows': 3}),
        help_text='Dejá constancia de por qué se eliminan estos registros.')
    frase = forms.CharField(label='Escribí LIMPIAR AGENDA para confirmar')

    def clean_frase(self):
        frase = self.cleaned_data['frase']
        if frase != 'LIMPIAR AGENDA':
            raise forms.ValidationError('La frase de confirmación no coincide.')
        return frase


@admin.register(ControlNumeracion)
class ControlNumeracionAdmin(ConsultaAdmin):
    def has_module_permission(self, request):
        return puede_confirmar_numeracion(request.user)

    def has_view_permission(self, request, obj=None):
        return puede_confirmar_numeracion(request.user)

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_permission(request):
            raise PermissionDenied
        state = estado_numeracion()
        form = ConfirmarNumeracionForm(request.POST if request.method == 'POST' else None,
            initial={'anio': state['anio'], 'ultimo_numero_libro': state['ultimo_numero_consumido']})
        if request.method == 'POST' and form.is_valid():
            try:
                next_number = confirmar_numeracion(anio=form.cleaned_data['anio'],
                    ultimo_numero_libro=form.cleaned_data['ultimo_numero_libro'], usuario=request.user)
            except ValueError as exc:
                form.add_error(None, str(exc))
            else:
                state = estado_numeracion()
                self.message_user(request, f'Asignaciones habilitadas. Próximo expediente: {state["proximo_numero_formateado"]}.')
                return redirect(reverse('admin:agenda_controlnumeracion_changelist'))
        context = {**self.admin_site.each_context(request), 'opts': self.model._meta,
            'title': 'Configurar numeración de expedientes', 'form': form, 'numeracion': state,
            'control': ControlNumeracion.objects.filter(pk=1).first()}
        if settings.AGENDA_PERMITIR_LIMPIEZA:
            context['limpiar_url'] = reverse('admin:agenda_controlnumeracion_limpiar')
        return TemplateResponse(request, 'admin/agenda/confirmar_numeracion.html', context)

    def get_urls(self):
        custom_urls = [path('limpiar-agenda/', self.admin_site.admin_view(self.limpiar_agenda_view),
            name='agenda_controlnumeracion_limpiar')]
        return custom_urls + super().get_urls()

    def limpiar_agenda_view(self, request):
        if not settings.AGENDA_PERMITIR_LIMPIEZA or not puede_confirmar_numeracion(request.user):
            raise PermissionDenied
        form = LimpiarAgendaForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            try:
                cantidad = limpiar_agenda_y_reiniciar_numeracion(
                    usuario=request.user, motivo=form.cleaned_data['motivo'])
            except ValueError as exc:
                form.add_error(None, str(exc))
            else:
                self.message_user(request, f'Se eliminaron {cantidad} expedientes. La numeración quedó en cero y bloqueada.')
                return redirect(reverse('admin:agenda_controlnumeracion_changelist'))
        context = {**self.admin_site.each_context(request), 'opts': self.model._meta,
            'title': 'Vaciar expedientes y reiniciar numeración', 'form': form,
            'cantidad': Agenda.objects.count(), 'correlativos': list(
                CorrelativoAnual.objects.order_by('-anio').values_list('anio', 'ultimo_numero')),
            'cancel_url': reverse('admin:agenda_controlnumeracion_changelist')}
        return TemplateResponse(request, 'admin/agenda/limpiar_agenda.html', context)
