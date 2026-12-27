# Agenda DPA en producción

Archivos de apoyo: `backend/.env.example`, `frontend/.env.example`, `deploy/agenda.service` y `deploy/nginx-agenda.conf`. Carpeta, puerto y dominios son propuestas según los demás sistemas de la DPA: verificarlos en el servidor.

## 1. Antes de desplegar

1. **Clave compartida.** `SIGNING_KEY` debe ser igual a la del portal y tener al menos 32 caracteres. Si es corta se puede adivinar y permite entrar como cualquier usuario. Cambiarla exige hacerlo a la vez en el portal y en todos los sistemas.
2. **Base existente.** Si Agenda ya estaba instalada, respaldar y mirar qué migraciones tiene. Las migraciones de este repositorio se rehicieron:

   ```bash
   pg_dump -Fc -h 127.0.0.1 -U agenda_user agenda_db -f /root/agenda_$(date +%F).dump
   venv/bin/python manage.py showmigrations agenda usuarios roles
   ```

   Si `agenda` muestra aplicada solo `0001_initial`, controlar que la tabla coincida con esa migración antes de migrar. Si la base tiene registradas migraciones con otros nombres (`select app, name from django_migrations`), no migrar hasta conciliarlas.
3. **Portal.** El sistema con código `agenda` debe tener la URL `http://agenda.dpa`, sin `/portal-access`, y estar asignado a los usuarios.

## 2. Instalar

```bash
cd /www/wwwroot/agenda.dpa/agenda_dpa/backend
python3 -m venv venv && venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env      # completar valores
venv/bin/python manage.py check --deploy
venv/bin/python manage.py migrate
venv/bin/python manage.py collectstatic --noinput
cd ../frontend
cp .env.example .env                        # antes de compilar
npm ci && npm run build
```

Copiar `deploy/agenda.service` a `/etc/systemd/system/`, adaptar el sitio con `deploy/nginx-agenda.conf` y luego:

```bash
systemctl daemon-reload && systemctl enable --now agenda
nginx -t && nginx -s reload
curl -H 'Host: agenda.dpa' http://127.0.0.1:8008/api/salud/     # {"estado": "ok"}
```

`check --deploy` avisa sobre HTTPS (W004, W008, W012, W016) mientras Agenda se publique por HTTP en la red interna. Con HTTPS, usar `HTTPS_ENABLED=true`.

## 3. Primer administrador y numeración

La persona entra una vez desde el portal y después:

```bash
venv/bin/python manage.py asignar_administrador CUIL
venv/bin/python manage.py confirmar_correlativo                 # solo consulta
venv/bin/python manage.py confirmar_correlativo --anio AAAA --ultimo-numero-libro NUMERO --usuario CUIL --confirmar
```

Mientras no se confirme, Agenda rechaza altas y **Trámites no puede presentar**. Una vez habilitada, el 1 de enero la numeración vuelve sola a `0001`. Si el libro del año nuevo no empieza en 1, confirmar el número antes de la primera alta.

## 4. Conexión con Trámites

En `backend/.env` de Trámites:

```dotenv
REGISTRO_EXPEDIENTES_URL=http://127.0.0.1:8008
REGISTRO_EXPEDIENTES_API_KEY=la misma clave que figura en EXPEDIENTES_API_KEYS de Agenda
```

- `ALLOWED_HOSTS` de Agenda tiene que incluir `127.0.0.1`; sin eso Trámites recibe 400.
- Trámites trae de Agenda el estado SIGEDoc y las anulaciones cada 15 minutos con `tramites-registro.timer`, que crea su instalador. Si Trámites ya estaba instalado, volver a pegar el instalador y desplegar.
- La letra de un expediente reservado por otro sistema no se puede editar: Trámites guarda el número completo y rechaza que cambie. Causante y asunto sí se pueden corregir.

## 5. Operación

- Registros: `journalctl -u agenda -n 100`.
- Respaldo diario de `agenda_db` con copia fuera del servidor. Probar una restauración.
- `AGENDA_PERMITIR_LIMPIEZA` queda en `false`: habilita borrar todos los expedientes y la auditoría.
- Quitarle el sistema a alguien en el portal puede tardar hasta 5 horas en cortar una sesión abierta. Para cortarla ya, desactivar el usuario en Agenda.

## 6. Mejoras pendientes

| Prioridad | Mejora |
| --- | --- |
| Alta | Rotar `SIGNING_KEY` si es corta, en todos los sistemas a la vez |
| Alta | Limitar intentos en `/admin/` con nginx (`limit_req`) o por IP |
| Media | HTTPS en la red interna: hoy tokens y contraseñas del admin viajan sin cifrar |
| Media | Revisar si los demás sistemas DPA firman sus sesiones con la clave del portal |
| Media | Retirar `GET /api/agenda/`, que devuelve todo sin paginar, si ningún sistema lo usa |
| Baja | Novedades cada 3 s y resumen cada 10 s por usuario: subirlos si crece la cantidad de usuarios |
| Baja | Exportar el listado a Excel/PDF e índice de búsqueda por texto cuando crezca el volumen |
| Baja | Ejecutar las pruebas automáticamente en GitHub |
