# MVP — Migración privada de clientes

Aplicación local para importar registros de clientes autorizados, normalizar campos y consolidar fichas. No usa APIs externas ni envía datos a terceros. No guarda los nombres de archivos, líneas ni campos ajenos a la ficha.

## 1. Instalación con Docker

En Windows, abre una terminal WSL con Docker Desktop iniciado (o una terminal Linux con Docker Compose):

```bash
git clone https://github.com/maarccorresa/MVP.git
cd MVP
cp .env.example .env
nano .env
```

Configura una contraseña propia, de al menos 16 caracteres (por ejemplo, una generada con un gestor de contraseñas). Ponla entre comillas simples en `.env` si contiene caracteres especiales. No uses una contraseña de ejemplo ni la subas a GitHub.

```dotenv
MVP_USER=admin
MVP_PASSWORD=TU_CONTRASEÑA_PRIVADA
MVP_PORT=3000
MVP_REGION=ES
MVP_AUTO_IMPORT=1
```

Guarda y arranca:

```bash
docker compose up -d --build
docker compose ps
```

Abre **http://localhost:3000** y usa el usuario y contraseña de tu archivo `.env`. No requiere Node, Redis, PostgreSQL ni instalar Python en el equipo anfitrión.

## 2. Importar información

El worker revisa `imports/` cada tres segundos. Copia únicamente archivos que estés autorizado a tratar. Para archivos grandes, cópialos primero con una extensión temporal como `.part` y renómbralos cuando la copia termine: no modifiques ni reemplaces un archivo mientras se importa. En Linux el usuario del contenedor (UID 10001) debe poder leer los archivos y acceder al directorio; no hace falta dar permisos de escritura al contenedor. No uses enlaces simbólicos.

Formatos admitidos:

| Formato | Alcance del lector |
|---|---|
| CSV, TSV, TXT | Filas delimitadas con cabecera/mapeo; también registros clave: valor con etiquetas separadas por comas |
| JSON | Array de objetos; un objeto o array con clave envolvente hasta 16 MiB |
| JSONL / NDJSON | Un objeto JSON por línea |
| SQL | INSERT INTO ... (columnas) VALUES (...), con múltiples tuplas y valores literales. Nunca ejecuta el SQL |
| DB, SQLite | Tablas de una base SQLite cerrada/sin WAL pendiente abierta de solo lectura |

No interpreta automáticamente texto libre sin estructura, volcados binarios de otros motores, relaciones entre tablas sin identificadores comunes, PostgreSQL COPY, expresiones SQL, ni todos los dialectos de INSERT. Usa archivos CSV o JSONL normalizados para esos casos. No se carga un archivo entero en RAM; los arrays JSON se leen incrementalmente y se escriben lotes de 1.000 filas. Hay un límite de 16 MiB por registro/sentencia SQL; divide volcados gigantes en INSERT más pequeños.

También se detecta automáticamente el siguiente formato TXT, con **una persona por línea** y datos etiquetados. Ejemplo ficticio:

```text
First Name: Persona, Last Name: Ejemplo, Phone Number: +12025550100, Bank Name: Banco Ficticio, S.A.
First Name: Otra, Last Name: Persona, Email: otra@example.test, City: Ejemplo
```

Se reconocen etiquetas como First Name, Last Name, Phone Number, IBAN Number, Bank Name y Email. El lector conserva comas que formen parte del valor (como la del nombre de un banco) y admite etiquetas de contacto repetidas. No almacena los campos ajenos a la ficha (por ejemplo City). Si la detección automática no se ajusta al archivo, indica `"format": "key_value"` en su mapeo local. Usa `"format": "delimited"` para forzar el formato CSV.

Ejemplo **ficticio**, sin credenciales ni datos de clientes reales:

```csv
nombre,apellido,apellido1,telefono,correo
Persona,Ejemplo,Demo,+12025550100,persona@example.test
```

Otro archivo con columnas diferentes:

```json
[
  {
    "full_name": "Persona Ejemplo Demo",
    "email": "persona@example.test",
    "phones": ["+12025550100", "+12025550101"],
    "correos": ["segundo@example.test"],
    "address": "Calle de ejemplo",
    "country": "ES"
  }
]
```

Como coincide el nombre completo y el correo/teléfono, estos registros se consolidan en una ficha. Si buscas el correo o teléfono antiguo o nuevo, se devuelve la misma ficha.

## 3. Campos

| Campo interno | Ejemplos de columnas reconocidas |
|---|---|
| nombre_completo | full_name, nombre_completo, cliente |
| nombre | first_name, nombre, name |
| apellido | apellido, surname, last_name, primer_apellido |
| apellido_1 | apellido1 (si existe apellido), apellido2, segundo_apellido |
| telefono | telefono, phone, mobile, phones |
| correo | email, correo, mail, correos |
| dni | dni, nie, nif, documento |
| calle | calle, street, address, direccion |
| calle_1 | calle1, calle2, address2, direccion2 |
| pais | pais, country, country_code |
| banco | banco, bank, bank_name |
| iban | iban, IBAN Number, cuentaiban, bankiban |
| ip | ip, ip_address, ipv4, ipv6 |

Todos los campos admiten distintos valores por ficha, incluidos nombres alternativos. Se eliminan duplicados normalizados. Solo se crea el nombre completo automáticamente cuando están disponibles nombre y primer apellido; no se adivina cómo dividir un nombre compuesto. Si solo existe el nombre completo, se podrán buscar sus palabras aunque no se conozca la división exacta.

No se guardan contraseñas, tarjetas, notas ni otros campos no definidos. Una fila sin nombre, DNI ni contacto no puede identificar a un cliente y se omite. Una IP o un banco no identifican por sí solos a una persona.

### Mapeo para columnas diferentes

El mapeo por cabeceras es automático para los alias conocidos, no un modelo neuronal. Para nombres de columnas desconocidos crea un archivo local en `config/` con el nombre del archivo de importación seguido de `.map.json`. Por ejemplo, para `clientes-2024.csv`, crea `config/clientes-2024.csv.map.json` **antes de copiar el archivo de datos**:

```json
{
  "encoding": "utf-8-sig",
  "delimiter": ";",
  "fields": {
    "NOM_CLI": "nombre",
    "COGNOM_1": "apellido",
    "COGNOM_2": "apellido_1",
    "TEL_CONTACTO": "telefono",
    "MAIL_2": "correo",
    "NIF_CLI": "dni",
    "EXTRA": null
  }
}
```

Si un TXT no tiene cabecera, indica `"header": false` y `"columns": ["full_name", "email", "phone"]` en el mismo orden que sus columnas. `columns` también sirve para INSERT sin lista de columnas; usa `table` para seleccionar una tabla SQL/SQLite. En JSON con objeto envolvente, indica `"json_key": "clientes"`. Cambia `encoding` a `cp1252` si procede. Para escapes de MySQL, indica `"mysql_backslash": true`. Para archivos con teléfonos nacionales de otro país compatible, indica `"region": "PT"` u otro código soportado.

Las reglas de teléfono nacional del MVP cubren ES, PT, US y FR (formato de nueve cifras sin prefijo troncal para FR). Los internacionales se normalizan sintácticamente a + y 7–15 dígitos; no se verifica la asignación del número ni se infiere que el titular viva en un país. Los DNI/NIE españoles y los IBAN se validan por checksum; se comprueba la longitud IBAN de los países incluidos en el código (no es un registro mundial completo). Las IP se validan como IPv4/IPv6. Los datos no válidos se omiten, por lo que conviene comprobar muestras antes de la migración completa.

Para obtener el banco a partir de IBAN español, proporciona una relación propia y actualizada de códigos de entidad en `config/banks.json`. Ejemplo ficticio:

```json
{
  "9999": "Banco de prueba"
}
```

Se conservan los bancos explícitos en los registros. No se adivina uno si el código no está en la lista. Ningún dato se enriquece consultando Internet.

## 4. Unificación y búsquedas

- DNI/NIE válido idéntico: coincidencia fuerte, siempre que no haya conflicto.
- Nombre completo normalizado y teléfono, email o IBAN idéntico: coincidencia corroborada.
- Teléfono y correo idénticos: coincidencia si los nombres conocidos no se contradicen.
- Una IP, una dirección, un apellido, un banco, un teléfono o un IBAN por sí solos **no fusionan fichas**. Si faltan datos o hay varios candidatos, se mantienen separadas.
- Si dos fichas tienen DNI distintos, no se fusionan, ni siquiera manualmente.

Puedes buscar por cualquier campo, usando la interfaz local. Los identificadores se buscan completos, los nombres por prefijo o palabras exactas (sin distinguir mayúsculas ni tildes). Si dos fichas son de la misma persona, selecciona ambas desde los resultados (puedes realizar más de una búsqueda) y pulsa **Unir fichas** tras verificarlas. Se conservan todos los valores únicos de ambas. La unión manual no tiene deshacer automático.

El MVP no usa coincidencias difusas ni un modelo NER y no garantiza que todos los datos parciales puedan atribuirse. Esto evita mezclar homónimos o cuentas familiares. Revisa las coincidencias dudosas y prueba con un conjunto anonimizado antes de importar todo.

## 5. Operación, volumen y seguridad

```bash
docker compose logs -f worker
docker compose stop
docker compose up -d
```

Los perfiles viven en el volumen Docker `mvp_data`, en SQLite WAL, con índices por campo/valor y palabras de nombre. El worker guarda solo la huella SHA-256 de cada importación, estado y contadores agregados; no guarda el archivo ni su nombre ni vincula filas a sus fuentes. Una importación completada no se repite al reiniciar. Una interrumpida reanuda desde su último lote confirmado si el contenido y mapeo son idénticos. Un error puede dejar lotes ya confirmados; corrige la causa y reinicia el worker. Cambiar datos o mapeo crea una nueva importación y puede crear nuevas fichas parciales, por lo que es importante validar el formato primero.

Si necesitas probar un archivo individual o identificar cuál da error, para primero el worker automático y ejecuta la importación manual:

```bash
docker compose stop worker
docker compose run --rm worker python -m mvp import /imports/clientes.csv
docker compose start worker
```

SQLite es una decisión del primer MVP, por simplicidad y para un único worker local. Tiene procesamiento incremental y búsquedas indexadas, no garantía de tiempo para seis millones de líneas; depende del número de campos, coincidencias, disco y CPU. En una prueba local con 100.000 filas sintéticas sencillas, la importación terminó en 7,2 segundos y una búsqueda exacta en aproximadamente 1 ms. No se ha hecho una prueba de carga a escala completa ni la misma prueba dentro de Docker. Si posteriormente necesitamos varios workers o acceso multiusuario, convendrá migrar a PostgreSQL.

La aplicación requiere autenticación y solo publica el puerto en 127.0.0.1. No la expongas a la red, no cambies el puerto a 0.0.0.0 en Compose ni la despliegues en un hosting público. Es un MVP monooperador, no una plataforma multiusuario. No hay cifrado de base de datos a nivel de aplicación ni auditoría por usuario; usa un disco local cifrado, protege el acceso al equipo y al volumen Docker, y mantén copias cifradas. Haz una copia antes de unir fichas o importar grandes volúmenes.

El repositorio solo contiene código. `imports/`, `config/`, `.env` y las bases de datos se ignoran en Git. No subas archivos reales, volcados, capturas ni copias del volumen. Para conservar una copia local mientras ambos servicios están parados, usa un procedimiento de copia de volumen Docker y almacenamiento cifrado. Nunca ejecutes `docker compose down -v` si quieres conservar los datos.

## 6. Pruebas

Con Python 3.12, sin paquetes adicionales:

```bash
python -m unittest discover -s tests -v
```

Las pruebas usan registros sintéticos y comprueban normalización, formatos, duplicados, coincidencias, reanudación, paginación y conflictos de DNI.
