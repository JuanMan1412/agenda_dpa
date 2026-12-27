from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from roles.models import Rol
from usuarios.administration import audit, lock_administration


class Command(BaseCommand):
    help = 'Da el rol ADMINISTRADOR a un usuario que ya ingreso desde el portal. Sirve para el primer administrador.'

    def add_arguments(self, parser):
        parser.add_argument('username', help='Nombre de usuario en el portal (CUIL).')

    @transaction.atomic
    def handle(self, *args, username, **options):
        lock_administration()
        user = get_user_model().objects.select_related('rol').filter(username=username, is_active=True).first()
        if user is None:
            raise CommandError('No hay un usuario activo con ese nombre. Tiene que ingresar una vez desde el portal.')
        anterior = user.rol.descripcion if user.rol else None
        if anterior == 'ADMINISTRADOR':
            self.stdout.write(f'{username} ya es administrador.')
            return
        user.rol = Rol.objects.get(descripcion='ADMINISTRADOR')
        user.save(update_fields=['rol'])
        audit(user, user, 'ROL_CAMBIADO', {'rol_anterior': anterior, 'rol_nuevo': 'ADMINISTRADOR', 'origen': 'consola'})
        self.stdout.write(self.style.SUCCESS(f'{username} ahora es administrador de Agenda.'))
