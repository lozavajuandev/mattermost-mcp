# mattermost-mcp

[English](README.md) · **Español**

Un servidor [MCP](https://modelcontextprotocol.io) para Mattermost. Tu agente de IA (Claude, Codex,
Grok…) lee y envía mensajes de Mattermost **como tú**: con tu cuenta, tus permisos y tu nombre en
cada mensaje, igual que hace el conector de Slack con Slack.

- Un solo fichero Python, `mattermost_mcp.py`. Solo librería estándar, Python ≥ 3.9. No hay nada
  que instalar.
- **Modo stdio** para una persona: corre en tu equipo con tu token de acceso personal.
- **Modo HTTP** para todo un equipo: un endpoint público al que cada petición llega con el token
  de Mattermost de quien la hace (OAuth o personal). El servidor no guarda credenciales.
- En inglés por defecto, en español con `MCP_LANG=es`.

¿Por qué no una cuenta de bot? Un bot escribe como bot y ve lo que le han dejado ver. Aquí el
agente ve exactamente lo que ves tú y escribe exactamente donde puedes escribir tú, y quien lo hace
cumplir es Mattermost, porque cada llamada va con tu propio token.

## Herramientas

| Herramienta | Qué hace |
|---|---|
| `whoami` | Con qué usuario actúa el conector y en qué equipos está |
| `list_channels` | Tus canales (públicos, privados, mensajes directos, grupos) |
| `search_users` | Busca personas para saber su @usuario |
| `read_messages` | Últimos mensajes de un canal o de una conversación directa |
| `read_thread` | Un hilo completo, a partir del id de cualquiera de sus mensajes |
| `search_messages` | Búsqueda con la sintaxis de Mattermost (`from:`, `in:`, `after:`, `"frase"`) |
| `send_message` | Envía a un canal, a un `@usuario` (DM) o a `@ana,@luis` (grupo); respuestas en hilo y adjuntos |
| `edit_message` | Edita un mensaje tuyo |
| `add_reaction` | Reacciona con un emoji |
| `find_people` | *Opcional.* Busca personas en el directorio de tu empresa. Solo existe si defines `MATTERMOST_PEOPLE_PATH`: ver [Directorio de empresa opcional](#directorio-de-empresa-opcional) |

Donde una herramienta pide un `channel` valen estas formas: `@usuario` (mensaje directo),
`@ana,@luis` (mensaje de grupo), `nombre-canal` o `~nombre-canal`, `equipo/nombre-canal`, el nombre
visible del canal, o su id.

## Inicio rápido (stdio, un usuario)

1. Descarga `mattermost_mcp.py`. Esa es toda la instalación.
2. Crea un token de acceso personal: en Mattermost, tu avatar → **Perfil → Seguridad → Tokens de
   acceso personal → Crear token**. Copia el *Access Token*; solo se muestra una vez. Si esa
   sección no aparece, tu cuenta no tiene activados los tokens de acceso personal: pídeselo a
   quien administre tu Mattermost. Todo lo que haga el agente sale como tú; si el token se filtra,
   revócalo en ese mismo sitio.
3. Registra el servidor en tu cliente.

### Claude Code

```bash
claude mcp add mattermost --scope user \
  -e MATTERMOST_URL=https://chat.example.com \
  -e MATTERMOST_TOKEN=TU_TOKEN \
  -e MCP_LANG=es \
  -- python3 /ruta/a/mattermost_mcp.py
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.mattermost]
command = "python3"
args = ["/ruta/a/mattermost_mcp.py"]
env = { MATTERMOST_URL = "https://chat.example.com", MATTERMOST_TOKEN = "TU_TOKEN", MCP_LANG = "es" }
```

### Claude Desktop, Cursor y otros clientes stdio (`mcpServers` en JSON)

```json
{
  "mcpServers": {
    "mattermost": {
      "command": "python3",
      "args": ["/ruta/a/mattermost_mcp.py"],
      "env": { "MATTERMOST_URL": "https://chat.example.com", "MATTERMOST_TOKEN": "TU_TOKEN", "MCP_LANG": "es" }
    }
  }
}
```

En modo stdio `send_message` adjunta ficheros por su ruta local
(`"files": ["/ruta/a/informe.pdf"]`).

## Modo HTTP multiusuario

Un endpoint para todos y **sin credenciales guardadas**: cada petición trae el token de quien la
hace, y el servidor reenvía ese token a Mattermost.

```bash
MATTERMOST_URL=https://chat.example.com \
MCP_PUBLIC_URL=https://chat.example.com/mcp \
MCP_LANG=es \
python3 mattermost_mcp.py --http --host 127.0.0.1 --port 8787
```

`MCP_PUBLIC_URL` es la URL que escribirán los usuarios, con su ruta (aquí `/mcp`). El servidor
habla HTTP sin cifrar: ponle delante un proxy inverso que termine el TLS (ver
[Modelo de seguridad](#modelo-de-seguridad)). El proxy tiene que mandar a este servidor dos cosas:

- el propio endpoint (`/mcp`), y
- `/.well-known/oauth-protected-resource` y todo lo que cuelga de ahí.

El endpoint puede compartir host con Mattermost, como arriba, o tener uno propio
(`MCP_PUBLIC_URL=https://mcp.example.com/mcp`).

### Cómo se inicia sesión

**Clientes con OAuth (Claude, ChatGPT, Claude Code, Codex…).** Una petición sin token recibe un
`401` cuya cabecera `WWW-Authenticate` apunta a los metadatos de recurso protegido
([RFC 9728](https://www.rfc-editor.org/rfc/rfc9728)) que sirve este servidor. Esos metadatos
nombran **al propio Mattermost (`MATTERMOST_URL`) como servidor de autorización**. El cliente hace
entonces el flujo OAuth contra Mattermost, el usuario ve el login normal de Mattermost, y el token
que emite Mattermost es el que el cliente envía a partir de ahí. Este servidor no interviene en el
flujo y nunca ve una contraseña.

Para eso Mattermost tiene que aceptar al cliente como aplicación OAuth. O bien:

- está activado *Dynamic Client Registration* en Mattermost, y los clientes se registran solos, o
- creas a mano una aplicación OAuth 2.0 en Mattermost (Integraciones → Aplicaciones OAuth 2.0) y
  pones su client id y su secret en el cliente.

Dónde están esos ajustes, y si existe siquiera Dynamic Client Registration, depende de tu versión
de Mattermost: consulta la documentación de Mattermost de la versión que uses.

En Claude Code:

```bash
claude mcp add --transport http mattermost https://chat.example.com/mcp
# con una aplicación OAuth creada a mano:
claude mcp add --transport http mattermost https://chat.example.com/mcp --client-id TU_CLIENT_ID --client-secret
```

**Clientes con cabecera fija (Grok y otros).** Envía un token de acceso personal:
`Authorization: Bearer <token de acceso personal>`.

```bash
claude mcp add --transport http mattermost https://chat.example.com/mcp \
  --header "Authorization: Bearer TU_TOKEN"
```

Al abrir la URL del endpoint en un navegador sale una página corta con estas mismas instrucciones.

### En qué se diferencia de stdio

- Los adjuntos viajan dentro de la petición como `{"filename": "...", "content_base64": "..."}`.
  Las rutas locales se rechazan: el servidor nunca lee su propio disco por cuenta de un usuario.
- El transporte es MCP Streamable HTTP, solo `POST`. No hay flujo del servidor al cliente: un `GET`
  al endpoint responde `405` (o la página de ayuda, si es un navegador). En `initialize` se emite
  un `Mcp-Session-Id` que después no es obligatorio; el servidor no guarda estado de sesión.
- `GET /health` (también `<endpoint>/health`) responde `{"status": "ok", "version": "..."}` sin
  autenticación.

## Docker

La imagen ejecuta el modo HTTP en el puerto 8787 con un usuario sin privilegios y con
comprobación de salud.

```bash
docker build -t mattermost-mcp .
docker run -d --name mattermost-mcp -p 127.0.0.1:8787:8787 \
  -e MATTERMOST_URL=https://chat.example.com \
  -e MCP_PUBLIC_URL=https://chat.example.com/mcp \
  -e MCP_LANG=es \
  mattermost-mcp
```

[`compose.example.yaml`](compose.example.yaml) es un punto de partida endurecido: sistema de
ficheros raíz de solo lectura, todas las capacidades quitadas, `no-new-privileges`, límites de
memoria y de procesos, y un ejemplo opcional de Traefik que sirve `/mcp` y
`/.well-known/oauth-protected-resource*` en el host de Mattermost. Cópialo a `compose.yaml` y
adáptalo.

Si el servidor corre junto a Mattermost, pon en `MATTERMOST_API_URL` la dirección interna (por
ejemplo `http://mattermost:8065`) para que las llamadas al API no salgan de la red de Docker.
`MATTERMOST_URL` sigue siendo la dirección pública: es la que ven los usuarios en los enlaces y a
donde los manda OAuth.

## Configuración

| Variable | Modo | Significado |
|---|---|---|
| `MATTERMOST_URL` | ambos, **obligatoria** | URL pública de Mattermost, p. ej. `https://chat.example.com`. Se usa en los enlaces y, en modo HTTP, se anuncia como servidor de autorización OAuth |
| `MATTERMOST_TOKEN` | stdio, **obligatoria** | Tu token de acceso personal. En modo HTTP no se usa |
| `MATTERMOST_API_URL` | ambos | URL interna para las llamadas al API, p. ej. `http://mattermost:8065`. Por defecto: `MATTERMOST_URL` |
| `MATTERMOST_TEAM` | ambos | Equipo por defecto. Solo hace falta si perteneces a varios |
| `MATTERMOST_SIGNATURE` | ambos | Texto añadido al final de cada mensaje enviado, p. ej. `_(vía agente)_` |
| `MATTERMOST_READ_ONLY` | ambos | `1`, `true` o `yes`: quita `send_message`, `edit_message` y `add_reaction` |
| `MATTERMOST_PEOPLE_PATH` | ambos | Ruta de un endpoint de directorio en el servidor de Mattermost, p. ej. `/plugins/com.example.directory/api/v1/people`. Activa `find_people`. Tiene que empezar por `/` |
| `MCP_LANG` | ambos | `en` (por defecto) o `es`: idioma de las descripciones de las herramientas, los resultados, los errores, la página de ayuda y el log. Cualquier otro valor equivale a `en` |
| `MCP_PUBLIC_URL` | HTTP, **obligatoria** | URL pública del endpoint, con su ruta, p. ej. `https://chat.example.com/mcp` |
| `MCP_RATE_LIMIT` | HTTP | Llamadas por minuto y usuario; cada mensaje de un lote cuenta. Por defecto `60` |
| `MCP_HOST` | HTTP | Valor por defecto de `--host`. Por defecto `127.0.0.1` |
| `MCP_PORT` | HTTP | Valor por defecto de `--port`. Por defecto `8787` |

Línea de comandos: `--http` elige el modo HTTP; `--host` y `--port` dicen dónde escucha.
`python3 mattermost_mcp.py --help` imprime este resumen (en inglés).

## Modelo de seguridad

- **Actúa con los permisos del propio usuario.** Cada llamada a Mattermost se hace con el token de
  la persona que usa el agente. El servidor no tiene cuenta ni privilegios propios: no puede leer
  ni escribir nada que esa persona no pudiera leer o escribir en Mattermost.
- **Los tokens se reenvían; nunca se guardan ni se registran.** En modo stdio el token vive en el
  entorno del proceso. En modo HTTP llega con cada petición, va a Mattermost y se descarta. Lo
  único que se conserva, en memoria y durante 60 segundos, es un hash SHA-256 de cada token que
  Mattermost acaba de aceptar, junto al perfil de su usuario, para que no cada mensaje cueste una
  consulta más. Pasados esos 60 segundos la entrada deja de usarse, y se borra la próxima vez que
  llegue ese token o que otra persona inicie sesión. No se escribe nada en disco.
- **En modo HTTP, ponlo detrás de un proxy inverso que termine el TLS y no lo expongas
  directamente.** El servidor habla HTTP sin cifrar, así que sin el proxy los tokens cruzarían la
  red en claro. Además toma la IP del cliente de la **última** entrada de `X-Forwarded-For`, que es
  la que añade tu proxy. Si se le llega directamente, un cliente puede poner ahí lo que quiera y
  saltarse el límite por IP. Con más de un proxy en la cadena, comprueba que la última entrada
  siga siendo el cliente real: si todas las peticiones llegan con la misma dirección, todos los
  usuarios comparten ese límite. Por defecto el servidor solo escucha en `127.0.0.1`.
- **Límites.** En modo HTTP: 60 llamadas por minuto y usuario por defecto (`MCP_RATE_LIMIT`; cada
  mensaje de un lote cuenta como una llamada) y 30
  tokens fallidos por minuto e IP de cliente, ambos respondidos con `429`; 30 MB por petición,
  respondido con `413`. En los dos modos: 20 MB por adjunto (uno mayor se rechaza) y 10 adjuntos
  por mensaje (los que pasen del décimo se ignoran). El límite por IP cuenta comprobaciones de
  token contra Mattermost: un token aceptado en los últimos 60 segundos no se vuelve a comprobar y
  no cuenta.
- **Qué se registra** (por stderr): la línea de arranque, con la dirección en la que escucha el
  servidor y las dos URL públicas; quién inició una sesión, desde qué IP y con qué cliente; los
  tokens rechazados (la IP, nunca el token); quién envió un mensaje a qué canal o usuario, y el id
  del mensaje; quién editó qué mensaje; y los errores inesperados, tal como los nombra Python.
  **Nunca el texto de un mensaje**, nunca un token.
- **Qué se le puede hacer hacer al agente.** Los mensajes que lee son texto no fiable escrito por
  otras personas, y puede escribir en tu nombre. El servidor le indica al agente que confirme
  contigo antes de escribir a otros salvo que se lo hayas pedido; deja activadas las
  confirmaciones de herramientas de tu cliente, o pon `MATTERMOST_READ_ONLY=1` para un agente que
  solo lea.
- **Los ids y nombres que vienen del agente** se validan o se codifican (percent-encoding) antes
  de entrar en una URL de Mattermost, y un nombre que sea `.` o `..` no se envía nunca, de modo que
  una referencia de canal o de mensaje manipulada no puede llegar a otra ruta del API.

Para avisar de una vulnerabilidad, ver [SECURITY.md](SECURITY.md).

## Directorio de empresa opcional

`find_people` responde a «¿quién lleva la contabilidad?», «¿quién sabe de X?», «¿quién falta
hoy?». Esos datos no están en Mattermost, así que la herramienta solo existe si le indicas un
endpoint que los tenga: pon en `MATTERMOST_PEOPLE_PATH` una ruta **de tu servidor de Mattermost**,
normalmente servida por un plugin tuyo. Sin la variable, la herramienta ni se lista ni se puede
llamar.

Sirve cualquier servicio que cumpla este contrato.

**Petición**

```
GET {MATTERMOST_API_URL o MATTERMOST_URL}{MATTERMOST_PEOPLE_PATH}?limit=15&q=garcia
Authorization: Bearer <el token de Mattermost del propio usuario>
X-Requested-With: XMLHttpRequest
```

| Parámetro | Se envía cuando el agente pasa | Significado |
|---|---|---|
| `limit` | siempre (15 por defecto, entre 1 y 50) | Número máximo de personas a devolver |
| `skill` | `skill` | Personas que saben de ese tema |
| `department` | `department` | Miembros de ese departamento |
| `absent=1` | `absent_today: true` | Personas ausentes hoy |
| `q` | `query` | Texto libre: nombre, puesto, departamento o extensión |

Se envía exactamente uno de `skill`, `department`, `absent` o `q`, con esa preferencia. Autenticar
el token y decidir qué puede ver ese usuario le toca a tu endpoint. El servidor espera la
respuesta hasta 20 segundos.

**Respuesta**: `200` con JSON.

```json
{
  "total": 1,
  "people": [
    {
      "name": "Alice Example",
      "mm_username": "alice",
      "job_title": "Engineer",
      "department": "Engineering",
      "manager": "Carol Example",
      "manager_username": "carol",
      "work_phone": "101",
      "mobile": "555-0100",
      "email": "(correo de trabajo)",
      "location": "Head office",
      "absent": true,
      "absent_until": "2026-01-15",
      "skills": ["python", "mattermost"]
    }
  ]
}
```

| Campo | Tipo | Notas |
|---|---|---|
| `people` | lista | Las coincidencias. Vacía o ausente significa «sin resultados» |
| `total` | número | Total de coincidencias, que puede ser mayor que las devueltas. Por defecto: la longitud de `people` |
| `name` | texto | Va primero en cada línea |
| `mm_username` | texto | Usuario de Mattermost; se muestra como `@usuario` para que el agente pueda escribirle |
| `job_title`, `department`, `location` | texto | |
| `manager`, `manager_username` | texto | Nombre del responsable y, opcionalmente, su usuario de Mattermost |
| `work_phone`, `mobile`, `email` | texto | |
| `absent` | booleano | Ausente hoy |
| `absent_until` | texto | Se muestra tal cual. Tiene preferencia sobre `absent` |
| `skills` | lista de textos | |

Todos los campos de una persona salvo `name` son opcionales; los que falten no aparecen en la
línea.

**Errores**: un `401` se trata como sesión de Mattermost caducada; un `404` como «el directorio no
está disponible»; cualquier otro código de error se le comunica al agente con su número.

## Desarrollo y pruebas

```bash
python3 -m unittest discover -s tests -v
```

Sin dependencias y sin red: las pruebas levantan un API de Mattermost falso en `127.0.0.1` y
ejecutan el servidor contra él, en los dos modos y en los dos idiomas. `tests/golden/` guarda
grabaciones de la última versión que solo hablaba español; la salida en español se compara con
ellas byte a byte. Ver [CONTRIBUTING.md](CONTRIBUTING.md).

## Licencia

[MIT](LICENSE).
