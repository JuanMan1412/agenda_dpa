from django.contrib import admin
from usuarios.models import PasswordHistory

@admin.register(PasswordHistory)
# admin --> agencia @admin.register(Agencia)
class PasswordHistoryAdmin(admin.ModelAdmin):
    # Nunca mostrar los hashes de contraseñas.
    list_display = ['id','user','created_at','updated_at']
    exclude = ['password']
    list_filter = ('user',)
    list_per_page = 10

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

