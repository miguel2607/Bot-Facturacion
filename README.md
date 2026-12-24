# Agente de facturas (Outlook + OneDrive)

El panel lee cada correo de Outlook segundos después de que llega, lee las facturas con IA,
guarda los archivos en OneDrive y muestra todo en http://localhost:8080.

## 1. Registrar la aplicación en Microsoft (una sola vez)
Microsoft exige que la aplicación esté registrada dentro de un directorio. Con una cuenta personal,
se obtiene uno al crear una cuenta de Azure.
1. Entra a https://entra.microsoft.com y busca **App registrations → New registration**.
2. Nombre: `Agente de facturas`. Será también el nombre de su carpeta en OneDrive.
3. **Supported account types**: `Any Entra ID Tenant + Personal Microsoft accounts`.
4. **Redirect URI**: plataforma *Public client/native (mobile & desktop)*, valor `http://localhost`.
5. Pulsa **Register** y copia el **Application (client) ID**. No hace falta crear ningún secreto.
6. Pega ese ID en `microsoft_client_id`, dentro de `config.json`.

## 2. Clave de la IA
Guarda la clave de Claude en la variable de entorno `ANTHROPIC_API_KEY` de tu usuario de Windows.

## 3. Preparar (una sola vez)
```powershell
py -m pip install -r requirements.txt
py conectar.py tu-correo@outlook.com   # abre el navegador para autorizar
py usuarios.py crear tu-nombre         # pide la contraseña, de 12 caracteres o más
```

## 4. Abrir
```powershell
py iniciar.py          # solo en este computador: http://localhost:8080
py iniciar.py tunel    # además muestra un enlace de internet para compartir
```
- Se cierra con Ctrl + C. Mientras está abierto, el computador no se suspende solo; si cierras la tapa, sí puede hacerlo.
- Si el panel o el túnel se cierran por un error, se abren otra vez solos.
- El enlace tarda unos minutos en aparecer: Cloudflare demora en publicarlo y el programa espera a que funcione.
- El enlace del túnel gratuito cambia cada vez que se abre y no tiene garantía de servicio: sirve para demostraciones.

## Año, mes y servicio
Las facturas se ordenan por su fecha de emisión. En el panel se elige el año, el mes (o todo el año) y el servicio; un punto
amarillo marca los meses con facturas por pagar. En OneDrive quedan igual: `Facturas/2026/12 - Diciembre/Luz`. Las que no
tienen una fecha legible van a «Sin fecha»; al corregirles la fecha pasan a su mes, con sus archivos.

## Chat
«Pregunta sobre…» responde sobre el servicio elegido. **Chat general** es otra conversación: responde sobre todos los servicios
que esa persona puede ver, y si no se aclara el periodo, sobre el año elegido.

## Ahorro solar
Es una página aparte de las facturas. Muestra lo que generan los paneles y cuánta energía y dinero ahorran en el año.
- **Generación**: se lee cada 5 minutos de la página del hotel (`solar_url`), que la recibe de FusionSolar. Solo entrega el día,
  el mes y el total, así que el panel guarda cada día. Los meses anteriores se escriben con «Escribir meses».
- **Precio del kWh**: promedio de los recibos de Luz del año (valor de la energía entre los kWh, sin alumbrado ni otros cargos).
- **Energía comprada**: va en los días que cobra cada recibo (su periodo de consumo), no en su fecha. Si cobra días de dos meses, se
  reparte según los días. Solo se comparan meses completos. En Facturas, cada recibo sigue en el mes de su fecha.
- **Ahorro**: energía generada por la diferencia entre el precio de la red y lo que cobran por kWh las facturas de Paneles solares.
  Esas facturas también completan lo generado en los meses sin lecturas. No cuenta sus otros cobros, como el lucro cesante. Supone que el hotel usa toda la energía de los paneles.
- Para verla hace falta el permiso «Ahorro solar»; para escribir meses, también el de corregir.
- Las facturas de compra o mantenimiento de paneles van en Otros.

## Qué correos se leen
`only_from` en `config.json` es la lista de remitentes que se leen; los demás correos ni se abren. Si se quita, se leen todos.
Las facturas electrónicas que traen el XML de la DIAN y un NIU conocido se leen directo de ese archivo (`dian.py`), sin gastar IA.
Los recibos de gas de Efigas llegan solo en PDF y también se leen sin IA (`efigas.py`), aunque un correo traiga varios contratos. `gas_contracts` en `config.json` dice cuáles se guardan: solo el del hotel; los de las casas de campo se omiten.

## Luz o Paneles solares, según el NIU
En `config.json`, `niu` dice de qué servicio es cada cuenta de energía. Ese número manda sobre lo que opine la IA. Si un recibo de
energía no trae un NIU legible, o trae uno que no está en la lista, va a Revisar con el motivo.

## Pagos
Cada factura llega como **Pendiente**. Al abrirla, «Marcar como pagada» pide la fecha y la pasa a **Pagadas**; desde allí
se puede devolver. Solo cambia en el panel: los archivos de OneDrive siguen en su carpeta. Los números del menú son las
facturas por pagar de cada servicio en el periodo elegido.

## Usuarios y permisos
Los administradores entran a **Administración**: indicadores, usuarios e historial de quién hizo qué.
- **Crear usuario**: se elige si es administrador o qué servicios puede ver, y si puede corregir, borrar y marcar pagos. El panel muestra una
  clave temporal una sola vez; esa persona la cambia al entrar.
- Los permisos cambian al instante. Quitar un usuario o darle otra clave cierra sus sesiones.
- Nadie puede quitarse a sí mismo, así siempre queda un administrador.
- Si se pierde el acceso, en este computador: `py usuarios.py crear nombre` crea un administrador o cambia la clave.
  También hay `lista` y `quitar nombre`.

La sesión dura 12 horas. Tras 5 intentos fallidos hay que esperar un minuto.

## Copias de seguridad
Cada día se guarda una copia comprobada de la base en `copias/`, y se conservan las 14 más recientes.
Para recuperar una: cierra el panel, guarda aparte `facturas.db`, copia la elegida en su lugar con ese nombre y abre el panel.
Están en el mismo disco: guarda alguna también en otro sitio.

## Avisos
Si algo falla durante 3 minutos (Outlook, OneDrive, la IA o las copias), sale una notificación de Windows en este
computador y otra cuando se arregla. El detalle queda en `panel.log`.

## config.json
- `folder_name`: carpeta principal de las facturas.
- `check_seconds`: cada cuántos segundos se pregunta a Outlook si llegó algo (mínimo 5).
- `history_months`: la primera vez que se conecta una cuenta, lee también los correos de estos últimos meses, de a pocos y sin
  frenar los nuevos. Si se cierra el panel, sigue donde iba. Cada correo con adjuntos es una lectura con IA que se paga. `0` lo desactiva.
- `days_back`: cuántos días hacia atrás se buscan correos. Si el panel estuvo apagado más tiempo, súbelo.
- `onedrive_permission`: `Files.ReadWrite.AppFolder` solo da acceso a la carpeta de la aplicación, pero
  solo existe en cuentas personales. Con una cuenta de empresa usa `Files.ReadWrite`, que da acceso a
  todo el OneDrive de esa cuenta.
- `read_junk`: `true` lee también Correo no deseado.
- `solar_url`: de dónde se lee la generación de los paneles. Sin ella, no se lee.
- `cloudflared`: ubicación de `cloudflared.exe`, para el túnel.
- `microsoft_tenant`: `common` acepta cuentas personales y de empresa.

## Notas
- Permisos: leer el correo (`Mail.Read`; no puede enviar ni borrar) y escribir en OneDrive.
- `microsoft_token.json` guarda la sesión: no lo compartas. Si vence, el panel avisa; repite `py conectar.py`.
- Las categorías están en `categories` de `config.json`, y qué va en cada una, en `category_help`. Si una factura cobra varios servicios, va en el de mayor valor. Al cambiar una categoría hay que reiniciar el panel y mover las facturas que ya la usaban.
- Se leen la bandeja de entrada y Correo no deseado; otras carpetas no. Lo que llega a no deseado va siempre a "Revisar" con su remitente.
- El correo y sus adjuntos (PDF, foto, XML o ZIP) se envían a la IA para saber si son una factura, aunque sean personales.
- Lee PDF (también escaneados), XML, fotos (JPG, PNG, WebP, GIF, BMP, TIFF), ZIP y correos reenviados como adjunto.
- No se leen las facturas que llegan como enlace a la nube ni las escritas en el cuerpo del correo.
- Las fotos HEIC de iPhone no se pueden abrir: si el correo parece una factura, queda en "Revisar".
- Los logos y firmas se descartan por tamaño. Las facturas borrosas, incompletas o dudosas van a "Revisar" con el motivo.
- Se guarda una factura por correo: si trae varias distintas, queda en "Revisar" para separarlas a mano.
- Al borrar una factura, sus archivos pasan a la carpeta "Facturas borradas" de OneDrive y se puede deshacer
  durante unos segundos. Queda copia en la tabla `deleted_invoices` y el correo no se vuelve a importar.
- Si la IA no logra leer un correo, se intenta 4 veces y después queda en "Revisar" con el archivo original.
- Al corregir una factura a mano, el panel y el chat usan los datos nuevos; el `resumen.md` de OneDrive conserva los originales.
- `sesion.key` firma las sesiones: no lo compartas.
