# Ivana Salón

App de gestión de una peluquería, **en producción y en uso diario real** desde
una tablet en el local. Facturación, clientes, agenda, caja, inventario,
reportes y administración.

Que esté en uso real cambia las prioridades: un número mal calculado se le cobra
a una persona, y un cambio que rompe la pantalla de facturar deja al local sin
poder trabajar. Ante la duda, verificar antes de dar algo por hecho.

## Cómo está armado

FastAPI + SQLAlchemy en el backend. El frontend es HTML, CSS y JavaScript a
mano: **sin frameworks, sin build, sin CDN**. Es a propósito — el local tiene
internet flojo y la app tiene que abrir rápido y andar aunque se caiga.

```
main.py          API + rutas de las pantallas + migraciones (1.800 líneas)
models.py        Tablas
database.py      SQLite local / PostgreSQL en producción (env DATABASE_URL)
auth.py          Contraseñas y tokens
seed_datos.py    Siembra inicial, idempotente
config_extra.py  Datos del negocio. main.py lo importa EN VIVO, no está en la base
pwa.py           La versión de los archivos y el service worker que se sirve en /sw.js
static/
  *.html         Una por pantalla, solo estructura
  css/           tokens → base → layout → components → app  (el orden importa).
                 Ojo con los nombres sueltos: `.num` era a la vez la tarjeta de
                 KPI de Caja, la columna de números de una tabla y el número de
                 un comprobante, así que las celdas se dibujaban con el fondo y
                 las esquinas de una tarjeta. Va acotada a su grilla (`.nums .num`)
  js/            El JS de facturar y admin, que son las grandes
  auth.js        Sesión, menú y helpers compartidos. También icono(), los
                 íconos de línea: la app no usa emojis; preguntar(), el cartel
                 de la app: no se usa confirm(), prompt() ni alert(); y
                 engancharBarraCobro(), la barra de abajo de Facturar y
                 Depilación, que sale mientras el botón de cobrar no se ve.
                 Y sinAcentos(), con la que filtra TODO buscador que busca en la
                 pantalla —"nunez" encuentra "Núñez", como en el backend—, y
                 sugerirEn(), las sugerencias de un campo: el <datalist> no
                 sirve porque el navegador lo filtra con acentos
  js/listas.js   Las cinco listas configurables (formas de pago, tipos de egreso,
                 descuentos, ajustes por ítem, alias): un solo dibujante que usan
                 Admin y el panel del lapicito de facturar
  js/generales.js Los dos números de la depilación (el pago a la ayudante y
                 quién lleva las sesiones) y el corte de los sueldos, que se
                 tocan desde Admin. El CSS, en components.css
  js/registro.js Horas y trabajos de cada una por semana, en Reportes: sigue el
                 período de la pantalla, en semanas enteras de sábado a viernes.
                 Los colores son `--serie-1..4` de tokens.css, validados para
                 daltonismo en los dos temas: una por persona y nunca más de cuatro
  js/senas.js    Tomar una seña y listarlas. El formulario lo usan Facturar
                 (peluquería), Depilación y la ficha, que pide de qué negocio es.
                 El CSS vive en components.css: estando en una sola pantalla, en
                 las otras salía sin estilo
  depilacion.html Depilación entera: tres solapas —cobrar, la sesión en curso
                 con su reparto y su cierre, y el historial, que es la lista de
                 sesiones con los tickets de cada una adentro—. El reparto lo
                 dibuja `repartoHTML()`, que usan la solapa y el cartel del
                 resumen: con dos, un día el cartel diría otra cosa. Las tablas
                 van adentro de un `.tabla-scroll` —que vive en components.css,
                 porque Caja tiene el mismo problema—: las columnas de plata no
                 se parten, así que abajo de 600px desbordaban la PÁGINA y en el
                 celular el botón de la última columna quedaba fuera
  escpos.js      Generador del papel de la comandera (ticket.html y facturar.js)
  pwa.js         Registra el service worker y pone los carteles de sin conexión
                 y de versión nueva. sw.js es el MOLDE del service worker,
                 manifest.json e iconos/ lo que pide la app instalable
```

## Levantarlo para probar

```bash
python3 -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Usuarios de la base local de prueba: `dueno` / `test1234`. **Los de producción
son otros** y no están acá. Si la base está vacía, el arranque la siembra solo.

Para trabajar con una copia de producción, `levantar_local.py` tiene dos
caminos: `--dump` restaura el `.dump` de `pg_dump` en un PostgreSQL local, y
`--json` mete el JSON de `/api/backup` en un SQLite, que es lo único que se
puede en una PC donde no se instala nada. Los dos dejan un usuario
`local`/`local1234`, porque el backup trae los de producción y sus contraseñas
no las sabe nadie. `--a-json` va del `.dump` al JSON, que es el formato que
viaja: el `.dump` sin `pg_restore` no se abre.

`cargar_depilacion.py depilacion_precios.txt` carga la lista de precios de
depilación sin pasar por la app. Ver más abajo, en las reglas.

`sembrar_demo.py` arma una base de DEMO aparte —`pelu_demo.db`— con cinco semanas
de ventas, agenda, sueldos, stock y depilación, todo inventado, para mostrar la
app con datos. Un comando y queda lista:

```bash
python3 sembrar_demo.py
DATABASE_URL=sqlite:///pelu_demo.db python3 -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Entra con `dueno`/`ivanademo26` y `empleado`/`mostrador26`: las de fábrica dejan
la barra roja de "tu contraseña sigue siendo la que vino de fábrica" arriba de
todas las pantallas. Se niega a escribir fuera de una base local y a rehacer una
que no tenga su marca en `config`, así que no puede pisar `pelu.db` ni una copia
de producción.

`simular_sueldos.py` carga un ciclo entero de trabajo para tres empleadas y
después se juega con el valor hora y la comisión desde la app. Factura por la
API, así los precios y las comisiones son los de un cobro de verdad; la duración
de cada trabajo sale del precio del ítem (el más caro del ciclo, 80 minutos).
Solo trabaja contra `127.0.0.1` y se deshace con `--borrar`.

Notas del entorno de trabajo (no del proyecto):

- `curl` necesita `--noproxy '*'` para pegarle a `127.0.0.1`.
- **Nunca `pkill -f uvicorn`**: mata el propio shell del agente. Si hay que
  levantar otro servidor, usar un puerto nuevo.
- Arrancar el servidor así, y esperar ~12 segundos antes de la primera consulta:
  `(setsid python3 -m uvicorn main:app --host 127.0.0.1 --port NNNN > log 2>&1 < /dev/null &)`
- Playwright: `playwright-core` está en el scratchpad; el navegador en
  `/opt/pw-browsers/chromium-1194/chrome-linux/chrome`.

## Las reglas del negocio que hay que respetar

Estas son las que ya se rompieron alguna vez. Cada una está explicada en el
código, en el lugar donde vive.

**Dos listas de precios.** Cada ítem tiene precio efectivo y precio
transferencia (`calcular_transfer`: efectivo × 1,1111 redondeado para arriba a
múltiplo de 100). El comprobante se ancla SIEMPRE al de transferencia; el
descuento por pagar en efectivo es la diferencia entre listas y se aplica al
cobrar, no al crear.

**Argentina es UTC−3 todo el año.** Todo se guarda en UTC, pero cuando el local
dice "hoy" habla del día argentino. El servidor corre en UTC, así que **a partir
de las 21:00 argentinas el servidor ya está en el día siguiente**. Usar
`hoy_argentina()` y `_rango_dia()`, nunca `date.today()`. Esto ya causó que los
egresos cargados a las 21:23 aparecieran en la caja del día siguiente.

**La caja se arma por la fecha de los PAGOS, no la del comprobante.** Un abono
que cierra la venta pertenece al día del servicio (`del_servicio: true`); uno
que salda una deuda vieja pertenece al día en que entra la plata. El backend
saca la fecha de `comp.fecha`: la pantalla dice cuál de los dos casos es, nunca
manda una fecha.

**El comprobante tiene dos fechas.** `fecha` es cuándo se atendió (manda para
caja y reportes) y `cargado` cuándo se anotó. Solo difieren cuando se anota un
servicio de un día anterior, y de ahí sale el "Anotado el x/x" del papel.

**El stock se mueve solo con la venta.** Un presupuesto es un precio que se
pasa, no mercadería que sale. Al anular un ticket el stock vuelve; al anular un
presupuesto no, porque nunca salió.

**Hay dos roles y un usuario de cada uno.** La dueña ve todo; el empleado ve
todo menos reportes, usuarios, backup, el fondo de caja y la corrección de stock
(el inventario lo lee, no lo edita). Las listas de Admin con las que se factura
todos los días —catálogo, formas de pago, tipos de egreso, descuentos, ajustes
por ítem, alias— las maneja también el empleado. La pantalla esconde lo que no
corresponde marcando el elemento con `data-dueno` o `data-empleado` y llamando a
`ajustarPorRol()`; eso es para no mostrar lo que no sirve, **nunca** el control:
el que frena de verdad es el backend, con `solo_dueno` o `es_dueno(user)`.

**El empleado no ve qué fue un egreso privado, pero sí que salió plata.** El
alquiler y los sueldos se anotan igual que todo, con `privado` puesto. En su
caja y en la lista de Facturar le llegan juntos, un renglón por forma de pago,
como "Sueldo" y sin concepto ni número (`egresos_para()`), y cuentan en sus
totales y en su arqueo: escondidos del todo, uno en efectivo le dejaba el
arqueo pidiendo plata que ya no estaba en el cajón. Se marcan por la
casilla al cargarlos o porque el tipo de egreso está marcado privado, que además
lo saca del desplegable de facturar. Un egreso que cargó el empleado **nunca** es
privado, aunque tipee un nombre de tipo reservado: esconderle lo que él mismo
anotó le deja el arqueo sin explicación. Y ojo con el `privado != True` a secas:
en SQL el NULL no entra, y `restaurar_backup.py` levantando un backup viejo
escribe NULL — por eso está `_no_privado()`.

**Anular un cobro, una seña o un comprobante no borra la fila: la marca.** `DELETE
/api/pagos/{id}`, `DELETE /api/senas/{id}` y `DELETE /api/comprobantes/{id}` exigen `?motivo=` —siempre, los dos
roles, todas las pantallas— y guardan `anulado_por`, `anulado_motivo` y
`anulado_en`. El empleado anula lo de **hoy**; en depilación, lo de **toda la
sesión mientras siga abierta**, que es la misma regla que para anular un ticket.
La dueña, cualquier fecha, y queda registrado igual. Borrar **de verdad** es
`DELETE /api/pagos/{id}/definitivo` (ídem señas), solo de la dueña y solo sobre
algo **ya anulado**: el quién y el por qué viven en la fila y no hay tabla de
auditoría, así que borrar en un paso no dejaría nada escrito. Lo decide
`exigir_poder_anular()` + `exigir_motivo()`. Anular un ticket marca además
cada cobro suyo, con "Se anuló el N-xxxxx: motivo", y la regla de la fecha se
mira contra el ticket Y contra cada cobro: una deuda saldada otro día tiene la
plata en otra caja. Un cobro que ya estaba anulado conserva su motivo. El
presupuesto pide motivo pero no fecha: no movió plata.

**Un cobro anulado no cuenta en ninguna parte, pero se sigue viendo.** Sale de
`plata_que_entro()` —caja, reportes, Excel y gráficos— y también de todo lo que
pregunta cuánto se pagó: el saldo del comprobante, la deuda de cada clienta, lo
que imprime el papel y cuánta seña quedó libre. Eso es `_pago_cuenta()`, y va en
**todas** esas consultas: con sacarlo solo de la caja, anular le quitaba la plata
al día y le dejaba el ticket saldado igual —la clienta sin deuda y sin haber
pagado—. La única que lo quiere todo es `armar_backup()`. Y se ve: la caja del
día lista las anulaciones aparte y tachadas, con motivo y quién, sin sumar a
ningún total; los reportes las cuentan en su propio renglón; y el comprobante
anulado tiene su filtro "Anulados" en Historial, tachado y con quién, cuándo y
por qué —uno que estaba a cuenta no tenía cobros y no quedaba a la vista en
ningún lado—. Su detalle se pide con `?anulado=true`: sin la bandera sigue siendo
404, que es lo que necesitan el papel y Facturar. Van por la fecha
**original** y no por la de la anulación: si contaran el día en que se anularon,
la caja de hoy mostraría el descuento de una venta de la semana pasada y ninguno
de los dos días cerraría solo. Un cobro anulado de un ticket que SIGUE vigente
también va en su detalle (`pagos_anulados`, con quién y por qué): si no, el
ticket queda "Pendiente" sin que nada diga por qué.

**El "Anular" de un cobro en Caja pregunta qué se anula**: el ticket entero o
solo el cobro, sin nada elegido, y la opción del cobro dice la deuda que queda.
Anulaban el cobro queriendo anular la venta, y el ticket quedaba debiendo todo
(N-00913, $206.000). El que salda una deuda vieja (`del_servicio` falso) solo
ofrece el cobro: la venta es de otro día.

**La depilación es otro negocio, no otra categoría.** Tiene su pantalla, su
facturación, su historial y su cierre del día, y nada de eso se mezcla con
peluquería: Sueldos es exclusivamente peluquería. Lo que las ata es el ítem
marcado `es_depilacion`, y de ahí sale todo lo demás:

- El catálogo se parte en dos: `/api/catalogo?de=pelu` (el default, sin
  depilación) lo usa Facturar, `?de=depi` la pantalla de depilación y `?de=todo`
  la agenda, que anota turnos de cualquier cosa.
- Un comprobante nace marcado `depilacion` cuando TODAS sus líneas lo son. Se
  guarda en el comprobante y no se deduce de las líneas: de esa marca cuelga
  cada lista paginada, y preguntarlo con un join por fila es la diferencia entre
  que el historial abra o no. `/api/comprobantes` la parte con `de=`, y de ahí
  cuelgan dos pantallas. **Historial arranca en `de=todo`** —es el historial del
  local, y lo de depilación va marcado al lado de la forma de pago— con un
  desplegable para acotarlo a uno de los dos; la marca de la fila se esconde
  cuando ya se está filtrando por depilación, que ahí la dice el filtro. Se
  combina con los otros filtros, así que "la deuda de depilación" es elegir
  Depilación y prender "Con deuda". Los filtros van en UNA fila y sin rótulos:
  eran cuatro, con su etiqueta adelante, y empujaban la lista media pantalla
  para abajo. El `de=depi` lo usa además la pantalla de depilación, que no lista
  comprobantes sueltos sino SESIONES, con sus tickets adentro (`sesion_id` en el
  mismo endpoint). Se busca "lo del lunes pasado", no "lo del 13".
- **La plata SÍ está en la caja del local.** La clienta paga en el mostrador y el
  efectivo queda en el cajón, así que sacarla de la caja dejaría el arqueo
  pidiendo menos plata de la que hay. Caja la cuenta y la marca; el resumen
  propio del día vive en la pantalla de depilación.

**Y no se paga por comisión: se reparte la SESIÓN.** El local abre una jornada al
mes solo para depilación —uno o dos días seguidos, lunes y martes—. La lleva
Carolina, que consigue la máquina, más una ayudante que a veces no es del salón:

    trabajos de depilación de la sesión, como se cobraron
    − gastos de la sesión (máquina + insumos + el pago a la ayudante)
    = resto  →  50% Carolina · 50% el salón, que pone el local

**La unidad es la sesión y no el día**, y eso no es cosmético: con el día, los
gastos cargados todos juntos caían sobre uno solo. Ese día quedaba en negativo
—y en negativo no se reparte nada ni se puede cerrar, así que el negativo no se
arrastraba a ningún lado— y el otro día se repartía entero. Medido: dos días de
$27.000 y $81.000 con una máquina de $50.000 cargada en el primero le pagaban
$40.500 en vez de $29.000, y los $50.000 de la máquina no se los descontaba
nadie.

Lo que hay que respetar:
- **Lo que entra se MARCA al cargarlo**, no se deduce de la fecha: el comprobante
  y el egreso nacen con `sesion_id`. Así entran bien la máquina pagada el viernes
  anterior y el trabajo anotado al otro día. El egreso conserva **su propia
  fecha** para la caja —la plata sale del cajón el día que sale—; de qué reparto
  se resta lo dice la sesión.
- **Una sola sesión abierta por vez.** Se abre eligiendo quién la lleva, que es de
  quien es la mitad; deducirlo de quién facturó más alcanzaba hasta el día que
  esa persona se olvida de ponerse en un ticket. Si se cobra o se carga un gasto
  sin abrirla, se abre sola con la de Admin: un cobro no se puede caer porque
  nadie apretó un botón, y la máquina se paga antes de atender a la primera.
- **Cerrada no quiere decir pagada.** `cerrada` es que no recibe más trabajo; lo
  pagado son sus liquidaciones. Una sesión cerrada sin pagar sigue a la vista en
  el historial y se paga desde ahí. Por eso la migración cierra todo lo viejo:
  dejarlo abierto haría que lo que se facture mañana caiga adentro de una jornada
  de hace tres meses. Y por eso **sin nada para pagar se cierra igual**, sin
  liquidación ni egreso: una sesión en la que solo se tomó una seña, o una que se
  reabrió para sacarle un ticket que no iba, si no quedaba abierta para siempre y
  se tragaba la jornada siguiente.
- **Y se puede REABRIR, que es de la dueña.** Cerrada no acepta nada: ni trabajo,
  ni un gasto, ni anular un ticket que no iba. Eso protege un reparto ya pagado,
  pero deja sin salida el error que se descubre después, así que
  `POST /api/depilacion/reabrir` la vuelve a abrir —una sola abierta por vez, así
  que la otra tiene que estar cerrada—. Los cierres no se tocan: lo pagado,
  pagado está. Si al corregirla la cuenta queda por debajo de lo cobrado, la
  pantalla no lo grita: cada cosa que se le toca después de cerrarla queda en su
  **historial de correcciones** (`anotar_correccion()`, con la parte de antes y
  la de después), la sesión se marca "Corregida" y listo. El cartel de alarma
  decía un número suelto que no explicaba nada; el historial dice qué ticket
  salió, cuál entró y cuánto movió cada uno.
- **Cada sesión se salda en su propio cierre, y las sesiones no se miran entre
  sí.** Si al corregirla le toca menos de lo que ya cobró, cerrarla deja un
  **"Ajuste sesión #N"** en la caja de hoy: un egreso de monto NEGATIVO, que es
  plata que vuelve al cajón. Al revés —le toca más— sale otro egreso con el
  mismo nombre y en positivo. Lo que NO se toca es el egreso del cierre viejo:
  esa plata salió del cajón de verdad, y bajarlo dejaría el arqueo de ese día
  pidiendo más de lo que hay. Se avisa antes de cerrar, con la cuenta hecha.
  El monto va firmado y no en una tabla aparte porque el arqueo, los reportes,
  el Excel y los gráficos ya suman los egresos: con el signo salen bien los
  cuatro sin tocar ninguno. Lo único que cambia es de qué lado se LISTA, y eso
  lo deciden `caja_dia()` y `_movimientos()`: un egreso negativo en la columna
  de egresos se lee exactamente al revés de lo que pasó.
- **La base son las LÍNEAS de depilación, no los comprobantes enteros.** Una
  sesión que además tuvo peluquería no se reparte por eso, y esa peluquería se
  paga por comisión como cualquier otro día. Por lo mismo, la comisión se excluye
  por LÍNEA. La marca está en el ítem (`es_depilacion`) y no en el nombre de la
  categoría, que se renombra desde Admin: la cuenta de la plata no puede depender
  de un texto.
- Entra **todo lo facturado**, cada línea en la lista con la que se cobró el
  comprobante: no importa si fue en efectivo o por transferencia, lo que se
  parte es la plata que entró al local (`base_facturada()`). Ojo que NO es
  `base_comision()`: la comisión de peluquería se paga siempre en efectivo
  porque la diferencia entre listas no es un descuento que se le hizo a nadie,
  pero el reparto de la sesión es otra cuenta y ahí lo que se parte es lo que
  cobró el local.
- **Y cada ticket cuenta lo que dice el PAPEL** (`diferencia_de_senas()`,
  `vale_el_ticket()`): la seña tal cual entró —que, sin descuento, es lo que dice
  el papel—, más lo del mostrador, más lo que falta. Las señas viejas en
  efectivo, cobradas con el 10% menos, cuentan lo que entró y no se les suma
  nada. La lista del ticket sola no alcanza: una seña de
  $7.000 en un ticket de $17.000 cobrado en efectivo tapa $6.300, y el papel dice
  seña $7.000 y total $9.000 —el ticket vale $16.000, no los $15.300 de la lista
  de efectivo—. Contándolo por la lista, a quien lleva la sesión le tocaban $350
  menos. Son solo las señas, que se aplican al crear el ticket: un abono
  posterior no mueve la cuenta de una sesión ya cerrada. Vale también para las
  sesiones que ya se habían pagado: en el local se liquidaban a mano con la
  cuenta bien hecha, así que `corregir_cierres_por_senas()` corrió UNA vez el
  último cierre de cada una —liquidación y egreso— a lo que salió del cajón, y
  lo dejó en sus correcciones. Es la única vez que se tocó el egreso de un
  cierre viejo, y por eso: el que estaba mal era el número, no la plata. El
  total de cada ticket en la pantalla de depilación es ese mismo `vale`.
- **Una cuenta ya cobrada no se vuelve a calcular con otra fórmula.** Las
  sesiones que ya estaban pagadas cuando el reparto pasó a contar todo lo
  facturado llevan `reparto_efectivo` y se siguen contando en efectivo. Sin esa
  marca, cada sesión vieja con tickets por transferencia aparecía debiendo plata
  sola —dos trabajos de $20.000 de lista pasaban la parte de $18.000 a $20.000—
  y la pantalla ofrecía cerrarla otra vez, con un egreso de verdad. La marca la
  pone una migración de datos, UNA sola vez, y no se mira "si tiene cierres":
  eso haría que la cuenta cambiara justo al cobrarla.
- Se reparte lo **facturado**, no lo cobrado: lo que se reparte es el trabajo
  hecho. Lo que falta cobrar se dice aparte y a la vista.
- **Solo restan los gastos DE esa sesión**, los que se cargan desde su pantalla
  y quedan con su `sesion_id`. No los egresos del día: uno de peluquería del
  mismo día le bajaría la mitad a quien lleva la depilación. Aparecen en Caja
  como cualquier egreso —la plata sale del cajón— pero marcados.
- La máquina y el pago a la ayudante tienen además su marca propia (`maquina`,
  `ayudante`) y no se reconocen por el texto del tipo, que renombrarlo haría que
  la pantalla ofrezca cargarlos de nuevo y el día se reparta con la máquina dos
  veces. El pago a la ayudante tiene monto fijo; la máquina **no**: se alquila
  por jornada y un día de pocas horas sale menos.
- Cargar un gasto abre la sesión si no había ninguna: la máquina se paga antes de
  atender a la primera, y pedir que ya hubiera movimiento para poder cargarla no
  dejaba cargar nada nunca.
- Los egresos **privados** no entran: el alquiler no es costo de la depilación, y
  el detalle se lo muestra a ella. Sin ese filtro, cerrar la liquidación —que
  crea un egreso privado con el sueldo, con fecha de hoy— le cambiaba la cuenta
  al día que se estaba cerrando.
- La sesión le toca a UNA sola persona, la que se eligió al abrirla. Si fuera "la
  que tenga alguna línea", la ayudante que atendió algo vería el reparto entero y
  el número aparecería dos veces. `empleada_del_dia()` quedó solo para la
  migración: es la regla con la que se liquidó lo viejo, día por día.
- La sesión se mira y se cierra en la solapa "Sesión actual". **Ahí adentro la
  empleada hace todo**: cobra, carga los gastos, devuelve una seña y la cierra.
  Se trabaja entre dos con una sola tablet y un código en el medio sería pedirlo
  diez veces por día. Por eso el egreso del cierre es
  privado **solo si lo cerró la dueña**: uno que cargó el empleado y no puede
  ver le deja el arqueo pidiendo plata que no está.
- La liquidación guarda la foto: `recaudado` es lo facturado en efectivo y
  `gastos` lo que se restó. **Una sesión se puede cerrar más de una vez**: la
  cuenta sigue viva, así que lo que se facture después de cerrar sube el reparto y esa
  diferencia se cobra con otro cierre. Con un cierre único, esa plata no se
  podía pagar por ninguna pantalla. Lo que no se toca después de un cierre son
  los gastos: moverlos cambiaría una cuenta ya liquidada.
- El monto de un gasto se corrige desde la pantalla, con las reglas de la
  SESIÓN —que no esté cerrada— y no con las de Caja, donde el empleado solo
  puede tocar lo de hoy: una sesión se cierra días después y para entonces ya no
  podría corregir nada.
**En Sueldos la depilación no existe.** Un día de su sesión se dibuja y se paga
como cualquier otro día: la pantalla no sabe nada de sesiones ni de repartos.
Lo que se le pagó por una jornada queda anotado en el egreso de ese cierre, que
es donde se busca. Un día con horas y sin ningún trabajo detrás queda marcado
`sin_respaldo`, que es el control que importa.

**Sueldos es la pantalla de la empleada, no un informe que se le muestra.**
Están TODOS los días desde el último pago hasta hoy (en blanco, no más de dos
semanas para atrás), aunque no haya pasado nada: es donde ella carga sus horas.
Los días que todavía no pasaron no se muestran y el backend los rebota, que un
casillero de horas en un día que no existe es plata.

Las horas de cualquier día las carga ella. Antes el backend pedía que el día
tuviera un trabajo suyo detrás y, si no, "pediselo a la dueña": el día que vino
y no facturó nada no tenía dónde declararse, y de los días que faltan no se
acuerda nadie. Un día con horas y sin ningún trabajo detrás queda marcado
(`sin_respaldo`) en la pantalla de la dueña y avisado al pagar: es lo único
que no se puede cruzar contra un comprobante, y el control va donde importa, que
es antes de pagar. No frena el pago: se puede venir a ordenar el local.

Y lo que frena el pago es **un día CON trabajos y sin horas**, no cualquier día
sin horas: con los días de la semana a la vista, esa regla no cerraría nunca. Un
día vacío es un día que no vino. Un trabajo sin duración sigue frenando igual.

**Se paga lo trabajado HASTA UN DÍA, no una semana.** `POST /api/sueldos/pagar`
recibe `hasta` y a varias empleadas juntas, en un solo pedido: o se pagan todas
o ninguna. Cada una queda con su liquidación y lo de después de `hasta` sigue
pendiente. Las semanas fijas obligaban a "pagos parciales" y "cerrar la semana
igual" cada vez que se pagaba un jueves; hoy eso es elegir el día. La tabla de
la dueña muestra todo lo pendiente hasta hoy, y el período se elige en el
cartel de pagar: "Desde" lo pone cada una (el día después de su último pago) y
"Hasta" viene con hoy. Lo que frena se resuelve ahí: a la que solo le falta el
horario del último día se le paga hasta el anterior (`hasta` propio en su
pago), o se la saca de ese pago, sin frenar a las otras.

**Un pago con un día de más se corrige corriéndole el `hasta` para atrás**
(`POST /api/sueldos/liquidaciones/{id}/recortar`, con motivo, solo de la dueña y
solo sobre el ÚLTIMO pago de cada una: los de antes tienen otro pago encima). No
se recalcula nada con los valores de hoy: se resta lo que la foto del cierre
había contado de los días que salen (`recorte_de_pago()`), y esos días vuelven a
pendiente. Lo que se cobró por ellos **queda de adelanto**, con la fecha y la
forma del pago, partiendo su egreso: la plata ya salió del cajón y el arqueo de
ese día tiene que seguir sumando lo mismo. Si la empleada la devuelve, se anula
el adelanto como cualquier otro.

**"No vine" se marca** (`horas_trabajadas.falta`): sin horas y sin trabajos,
pero dicho, para que un día en blanco no se confunda con uno que todavía no se
cargó. Lo marca ella o la dueña, desde el día o desde la tarjeta de Hoy, y se
deshace. Con trabajos a su nombre ese día no se puede: si facturó, vino. No mueve
plata y la agenda no se entera; Horas y trabajos de Reportes las cuenta.

**Las horas de los trabajos se restan del MISMO día.** Si un día duraron más que
las horas declaradas, ese día paga cero horas y no le quita a los otros.

**Un pago mixto son dos egresos**, uno por forma, y no uno que diga "Mixto": el
arqueo suma por forma de pago (`sacar_de_caja()`). Vale para el sueldo y para el
adelanto.

**Los adelantos y los productos se descuentan del próximo pago**
(`MovimientoSueldo`). El adelanto sale de la caja el día que se da, con su
egreso, que es privado solo si lo dio la dueña —el mismo criterio del cierre de
depilación—, y Caja no lo puede tocar: se anula desde Sueldos, que es lo que
deja de descontarlo. El producto sale del stock al llevárselo y no mueve plata;
el precio lo pone ella y al lado queda el de lista, que es lo que mira la dueña
antes de pagar. Si lo paga en el momento es un ticket a su nombre como cualquier
otro, con un ajuste por unidad que lleva la lista al precio que se dijo. Anular
marca y pide motivo, como un cobro: la empleada lo de hoy, la dueña cualquiera
que no se haya descontado todavía. Llevan `clave`, como los cobros.

**Domingo y lunes, "Pelu cerrada"** (`DIAS_CERRADO` en `config_extra.py`). Los
dos van juntos en un renglón con un botón por día —"Vine el domingo"— y abrir
uno es cargarle las horas: queda abierto solo para ella y solo en Sueldos. **No
está atado a la agenda**, que abre esos días para la depilación. Y
no pide horas: un trabajo hecho con la pelu cerrada se paga con su comisión sola
y no frena el pago. Un día cerrado en el que pasó algo se dibuja como cualquier
otro, que esconder un día con plata adentro sería perderla.

**El fijo por semana** (`empleados.fijo_semanal`) es para quien cobra un monto
y no por hora, como el que administra: se suma una vez por cada viernes del
período, así que se cobra por semana cerrada de sábado a viernes —pagado hasta
un jueves, esa semana queda para el pago siguiente—. **Rige desde la semana en
que se pone** (`fijo_desde`, el sábado de esa semana): calculado desde el último
pago, ponérselo a alguien pagado hace un mes le sumaba cuatro semanas de golpe,
encima de las horas con que ya se habían pagado. Se suma a lo demás —si además
tiene valor hora o comisiones, cobra todo—. Se pone en Valores y comisiones, va
en la columna de horas de la tabla y la liquidación lo guarda en `total_fijo`.
Con fijo, unas horas cargadas sin valor hora no frenan el pago.

**No hay valores generales: el valor hora es de cada empleada y la comisión de
cada servicio.** Se manejan en Sueldos, en la solapa "Valores y comisiones", que
es solo de la dueña. Un servicio sin número no paga comisión (`pct_de()`), y una
empleada sin valor hora no cobra horas: no se le inventa uno, y cerrar con horas
para pagar y sin valor hora se frena. La comisión la cambia la dueña y nadie más
—`exigir_dueno_comision()`—, aunque el empleado maneje el catálogo en Admin.
**Admin es solo el catálogo** —nombre, precio, categoría, producto,
depilación— y no muestra ni filtra comisiones: con las dos pantallas tocando lo
mismo no se sabía cuál mandaba. La migración que los sacó
(`pasar_generales()`) copió el general a cada una y a cada servicio que no tenía
el suyo, UNA vez, así que ningún número cambió.

**Las horas del día se cargan como horario**, de una a cuatro tandas —entré,
salí, volví, me fui—, y no como un número de horas suelto. `horas_trabajadas`
guarda las tandas (`desde`/`hasta` y sus pares 2, 3 y 4) y los minutos, que son
lo que se paga y lo único que tienen las filas de antes. **Un día sin horas viene
en blanco**, aunque tenga horario en la agenda: con el de la agenda puesto se
guardaba de un toque sin mirar si fue así, y cada hora de más es plata.

**Cuánto duró cada trabajo lo carga ella, uno por uno.** El catálogo no tiene
duración, por decisión de la dueña, y un trabajo sin duración frena el pago. Lo trabajado antes del cambio
sigue con la del catálogo (`items.duracion_min`) hasta la fecha que guarda
`duracion_a_mano_desde()`: pedirle de golpe dos semanas de duraciones frenaba
todos los pagos. El cierre guarda el número en el trabajo, así que lo pagado no
se mueve.

**Quién cobra sueldo es una casilla** (`cobra_sueldo`), no tener código. La que
no la tiene no aparece para pagar, no entra a Sueldos y no tiene valor hora. La
que se agrega en Admin nace con la casilla puesta.

**El código lo elige la empleada y la dueña lo ve.** La primera vez que entra, la
que no tiene código lo elige con el teclado, dos veces
(`/api/sueldos/elegir-codigo`); después ya no se puede pisar por ahí. Se guarda a
la vista (`codigo`) para que la dueña lo tenga a mano si alguien se lo olvida, y
solo a ella se lo devuelve `/api/empleados`: esa lista la pide también el
desplegable de facturar. Los códigos de antes estaban con hash: se completan solos
la próxima vez que cada una entra.

**El corte de los sueldos es UNO para todo el local**, no uno por empleada: el
borón y cuenta nueva de lo que se pagó a mano antes de la app. Se dibuja con
`panelCorteSueldos()` en `generales.js`, en Admin, y lo que deja afuera lo contesta el backend
(`GET /api/sueldos/arranque?fecha=`), que es el que sabe lo que cada una tiene
pendiente: contándolo en la pantalla, el cartel decía los ciclos de la empleada
que estaba abierta y parecía que el corte valía solo para ella.

**La migración a sesiones agrupa lo viejo por día**, que es como se trabajó y se
liquidó: así ningún número cambia. Todas quedan cerradas, pagadas o no. La
excepción es **la jornada que están trabajando ahora**: los días seguidos sin
pagar que terminan hoy o ayer son UNA sola sesión, y queda abierta. Partida en
dos, la máquina de los dos días caería sobre uno solo, que es el problema que
las sesiones vienen a arreglar.

**La lista de precios de depilación se siembra sola.** `sembrar_depilacion()`
corre al arrancar y la carga si la base no tiene ninguna zona, con marca en
`config` para que sea UNA sola vez: en producción no hay consola —se deploya
haciendo push— y sin esto la lista habría que tipearla en la tablet. Corriendo
cada vez, le pisaría a la dueña los precios que haya corregido desde Admin.

**Y se puede cargar o corregir con un script.** No se cobra por
zona sino por CANTIDAD de zonas —"3 zonas", "5 zonas"— y son dos listas, mujeres
y masculino. Está en `depilacion_precios.txt` tal como está impresa en el local,
con los precios de TRANSFERENCIA, y la carga `cargar_depilacion.py`, que escribe
directo contra `DATABASE_URL` sin pasar por la app. De la lista impresa saca el
precio de efectivo —10% menos— y controla que `calcular_transfer()` de ese
efectivo devuelva exactamente el precio impreso; si alguno no cierra, no escribe
nada. Veinte renglones tipeados a mano en la tablet son media hora, y un número
mal puesto se le cobra a alguien.

Una zona suelta se agrega desde la pantalla, con la casilla "+ Agregar" de cada
lista, y ahí también se pone el precio de TRANSFERENCIA: es el que está impreso
y el único orden en el que se copia un renglón del papel sin hacer ninguna
cuenta. El de efectivo lo saca el backend con el mismo `efectivo_de()` del
script, y un precio que no cierra se rebota con 400 en vez de guardar uno que en
el papel saldría distinto. Es al revés que el catálogo de peluquería, que se
carga en efectivo.

**La seña es plata de la clienta, no un pago de un ticket.** Se toma sin
comprobante y entra a la caja del día en que se cobra. Desde Facturar, con
"+ Seña" al lado del cliente; desde la pantalla de depilación, y desde la ficha
de la clienta, que es donde se la pide cuando llama por teléfono. Las tres
dibujan el mismo formulario (`panelSena()` en `senas.js`). La lista que se ve en
depilación es la de TODAS las señas de depilación sin usar, no la de la clienta
que se está facturando: es el pizarrón de lo que el local debe trabajo, y la que
viene hoy puede no ser la que señó ayer.

**Cada seña es de UN negocio y salda solo ese** (`senas.negocio`: `pelu` o
`depi`). Una de depilación puesta en un corte le gasta a la clienta la plata que
había dejado para la jornada de dentro de un mes, y al revés. Facturar toma y
aplica las de peluquería; Depilación, las suyas; la ficha pregunta de cuál es, sin
nada elegido de entrada: una seña en el negocio equivocado no salda nunca. El
freno está en `_aplicar_senas()`, que busca las libres del negocio del ticket
(`negocio_de()`). Las de antes eran todas de depilación —la migración marca
`pelu` solo las que ya se habían usado en un ticket de peluquería—. Y nació por
un error de verdad: una clienta dejó $45.000 para peluquería, no había dónde
anotarlo y quedó como seña de depilación. Como la seña no es de ninguna sesión
—la tabla no tiene `sesion_id`—, **la que no se usa queda libre para la próxima
vez**, que es justo para lo que se toma.

**Y no entra en el reparto.** La base son las líneas facturadas, no los pagos:
una seña es trabajo que todavía no se hizo. Cuando la clienta viene, esa sesión
cuenta el trabajo ENTERO —aunque parte ya estuviera pagada— y ahí se reparte. Lo
contrario le pagaría a quien lleva la sesión por un trabajo que todavía no hizo,
y después se lo descontaría del que sí.

**La seña de depilación no tiene descuento**, ni en efectivo: una seña de $5.000
son $5.000 en el cajón y en el ticket se resta tal cual, a la par de la lista de
transferencia; el 10% es solo del resto que se paga en efectivo en el
mostrador. **La de peluquería en efectivo sí lo tiene**, como todo lo que se paga
en efectivo en peluquería, y se carga como el precio de un producto: se escribe
lo que entra. Una seña de $45.000 en efectivo lleva `con_descuento`, así que vale
$45.000 contra la lista de efectivo y $50.000 contra la de transferencia: lo de
un producto de $45.000, con el mismo redondeo a $100. Una parte suya vale su
proporción de ese total, que redondear cada parte regalaría el redondeo dos veces.
Lo decide `crear_sena()`, que con `valor` en vez de `monto` hace la cuenta al revés. Las señas de depilación en efectivo de antes
también se cobraban con el 10% menos: llevan `con_descuento`, puesto UNA vez por
migración, y siguen valiendo lo que se le dijo a la clienta (`lista_de_sena()`). Al facturarle, se aplican todas las que tenga libres y cada una deja un
abono con `sena_id`. **Ese abono no es plata del día**: ya entró. Por eso
`plata_que_entro()` saltea los abonos con `sena_id` y suma las señas cobradas, y
todo lo que cuenta plata por fecha —caja, reportes, el Excel, los gráficos— pasa
por ahí. Contándolos dos veces, el arqueo pide más efectivo del que hay en el
cajón y no avisa por qué. El filtro va por el id y no por el texto "Seña", que se
puede tipear distinto.

**Cuánto tapa una seña depende de en qué lista está escrita cada cosa**
(`sena_saldado()`). El 10% es de la plata que entra en EFECTIVO, no del trabajo,
y la seña entró antes:

| La seña fue en | La cuenta está en | Tapa |
|---|---|---|
| Cualquiera (sin descuento) | Transferencia | el monto, tal cual |
| Cualquiera (sin descuento) | Efectivo | monto × 0,9 — la cuenta ya viene con el 10% sacado y esa plata entró sin descuento |
| Efectivo con descuento | Transferencia | `calcular_transfer(monto)`, como un producto |
| Efectivo con descuento | Efectivo | el monto, tal cual |

Las dos puntas se rompieron alguna vez. Sin la primera, señar $10.000 en
efectivo y pagar el resto por transferencia salía $1.111 más caro que pagar todo
junto en efectivo. Sin la segunda, una seña de $5.000 por transferencia sobre un
trabajo de $20.000 pagado en efectivo le regalaba el 10% de la seña: entraban
$18.000 cuando correspondían $18.500.

**La cuenta se lee de arriba a abajo, y es la misma en las cinco pantallas.**
Subtotal en transferencia, la seña que ya dejó, subtotal otra vez y recién al
final el 10% de pagar en efectivo; el total es lo que pone sobre el mostrador
HOY, porque la seña ya la pagó. El descuento sale de RESTAR y no de multiplicar:
así la columna cierra siempre y el total que se le dice a la clienta es
exactamente el que cobra el backend. La arma `cuentaDeComprobante()` en
`escpos.js` —el archivo que cargan las cuatro pantallas que la dibujan: el
papel, la vista de impresión, la ficha del cliente y el historial—. La pantalla
de depilación tiene la suya, porque ahí todavía no hay comprobante: son los
mismos renglones y tiene que dar lo mismo. Si fueran cuatro cuentas, un día el
papel que sale al cobrar diría otra cosa que la ficha.

**Y en el JS se redondea con `EscPos.redondear()`, nunca con `Math.round`.** El
backend usa `round()` de Python, que manda el medio peso al PAR, y `Math.round`
lo manda para arriba: el 15% de $4.550 son $682,50, y Facturar decía $3.867
mientras el backend cobraba e imprimía $3.868. Pasa solo con precios que no
terminan en 00, pero pasa, y en el mixto el resumen que se aprobaba no era el
que se anotaba.

Los abonos de seña no se repiten abajo, en lo recibido: ya se restaron arriba, y
listados otra vez lo recibido sumaba más que el total. Por lo mismo la tarjeta
del historial y la de la ficha muestran `cobrado`, que es lo que entró sin
contar señas, y no `ingresado`. Con una excepción: la seña que tapó la cuenta
ENTERA deja la fila en $0, que en una lista se lee como un ticket vacío; ahí va
el total del ticket y la forma de pago dice "Seña". Lo decide `montoDeTarjeta()`
en `escpos.js`, uno solo para las dos pantallas, y `_monto_tarjeta()` en
`main.py` lo repite para ordenar por monto: con otro número, el orden manda al
fondo de la lista un ticket que la lista misma muestra entero.

**Y lo que se MUESTRA de una seña es el número que se le dijo al tomarla**
(`dichoSena()` en `senas.js`): la de peluquería en efectivo, en efectivo, y la
ficha aclara al lado lo que vale por transferencia; las demás, en la lista de
transferencia, aclarando lo que entró. Vale para el cartel de "tiene $X de seña"
y para la ficha. Las cuentas usan `valorSena()` y `valorSenaEfectivo()`, cada una
contra su lista. Con el número del cajón, una seña de depilación de $5.000
pagada en efectivo avisaba $4.500: menos de lo que esa seña iba a tapar.

**La comisión sale de lo que la clienta terminó pagando por ESE trabajo.**
`base_comision()` arranca del precio efectivo, le aplica el ajuste de la línea y
después el descuento del comprobante. Lo que NO baja la base es la diferencia
entre la lista de transferencia y la de efectivo: no es un descuento que se le
hizo a nadie, son las dos listas de precios. Por eso se parte del efectivo y no
del de transferencia. Lo ya cerrado no se recalcula nunca: cada liquidación
guarda `base` y `comision` como estaban ese día.

**El cobro de depilación va en UN solo pedido.** `POST /api/comprobantes` con
`aplicar_senas` y `cobrar` crea el comprobante, aplica las señas y registra el
abono en la misma transacción: o queda cobrado o no queda nada. Eran tres
llamadas —crear, aplicar señas, cobrar— y con el internet del local la que no
llegaba dejaba el ticket cobrado a medias: con seña quedaba cobrado SOLO con la
seña y el resto como deuda, y si lo que fallaba era la consulta del saldo, el
`if (c.saldo > 0)` con `c.saldo` en `undefined` se saltaba el cobro **sin
avisar**. **Facturar también cobra en uno**, sea como sea: entero con `cobrar`
(y el `alias` de la transferencia), el **pago mixto** con `mixto: {efectivo,
alias}` —el backend anota el efectivo, calcula cuánto tapa y la transferencia es
lo que falte— y **a cuenta** con `forma_pago: "cuenta"` y, si deja algo hoy,
`deja: {monto, forma, alias}`, que en efectivo tapa como efectivo
(`_cobrar_deja()`). En dos pedidos, el segundo que no llegaba dejaba el ticket
cobrado a medias. Las banderas vienen apagadas por defecto.

**En Facturar y en Depilación el cobro es un solo botón que dice lo que va a
pasar**: "Cobrar $53.000 en efectivo", "Dejar todo a cuenta". La forma se elige
en fichas pegadas a la cuenta (cuatro en Facturar, dos en Depilación, que cobra
siempre entero), con el total de cada lista a la vista —en Depilación ya con la
seña descontada—, y no hay otro camino para lo mismo: con un botón "Dejar a cuenta" al lado de la forma elegida, un
ticket en efectivo quedaba a cuenta sin querer (N-00661 a cuenta y N-00662
cobrado, la misma clienta, dos minutos después). Por eso el cobro normal no
tiene cartel: el botón es la confirmación.

**Y cada cobro lleva su `clave`.** Un pedido puede llegar y perderse la
respuesta: la pantalla dice "no se pudo" y el segundo toque creaba otro ticket
cobrado. La pantalla arma la clave con `claveDeCobro()` (`auth.js`), la guarda
en el borrador y la repite en cada reintento hasta que sale bien; el backend,
con una clave que ya vio, contesta lo que hizo esa vez **si el pedido es el
mismo**. Si en el medio cambió algo —otra zona, otro monto— o eso se anuló,
contesta 409 diciendo qué había entrado, y la pantalla suelta la clave:
contestar "cobrado" con lo viejo haría creer que entró lo que se ve. Va en el alta del
comprobante y en cada abono: un abono parcial repetido no lo frena el saldo,
porque todavía alcanza. **Un camino nuevo que cree un ticket o un pago tiene que
mandarla.** Y `registrar_pago()` traba el comprobante hasta el commit: dos
abonos al mismo tiempo leían el mismo saldo y pasaban los dos el tope.

**Anular un comprobante devuelve las señas que había usado.** Quedaban
apuntando al comprobante anulado: no saldaban nada y tampoco volvían a aparecer
como disponibles, así que esa plata se le perdía a la clienta sin que nada
avisara. Por dónde pasó la seña lo cuenta su abono, que queda anulado y no se
borra: `senas_en_anulados()` lo lee y la ficha dice "estuvo en N-xxxxx, anulado".
El trío `anulado_*` de la seña NO se usa para esto: ese es el de la seña
devuelta. En depilación se anula desde su propio historial lo de **toda la sesión
mientras siga abierta**, no solo lo de hoy: la jornada dura dos días y el error
se encuentra al otro, cuando se cierra la cuenta. Cerrada sí frena —el reparto
ya se liquidó y sacarle un ticket le cambiaría la cuenta a lo que se pagó—, que
es la misma regla de los gastos de la sesión. El que frena es el backend; la
pantalla solo deja de ofrecer el botón.

**La seña no es un ítem del catálogo.** Cargada como ítem SUMA al ticket en vez de
descontar, y después la seña de verdad descuenta aparte: pasó, y al cliente se le
cobraron $4.500 de más. Por eso `_no_es_sena()` rebota el ítem que se llame así,
al crearlo y al renombrarlo, y también la línea a mano o el extra de un ticket con
esa palabra en el nombre: es un cobro de peluquería con otro nombre.

**Los extras no los toca ningún descuento.** Entran al final, después de todo.

**Ajuste por línea: porcentaje O monto fijo**, nunca los dos. Va por unidad y
con signo. El monto se resta igual de las dos listas.

## Cómo se ve

Papel, tinta y bronce, con Lora para los títulos y los montos grandes y Karla
para todo lo demás. Las reglas que la mantienen así:

- **Un solo fondo.** Una sección no es una caja: va sobre el fondo y la separan
  el aire y un filete (`.card` no tiene fondo ni borde). Lo único que se despega
  (`--bg-elevado` y `--sombra-elevada`) es lo que flota o se está armando: el
  ticket de Facturar y de Depilación, el detalle abierto de un comprobante, una
  semana de Sueldos, un modal. Una lista es filas con un filete, no tarjetas.
- **Un solo relleno dorado por pantalla**, el de la acción principal (Cobrar,
  Agendar, Ingresar). Lo elegido —pestaña, chip, categoría— es un tinte con
  filete (`--bg-elegido`), y lo secundario un relleno apenas (`.b-out`).
- **Mayúsculas espaciadas solo en los encabezados de tabla.** Rótulos, menú,
  categorías y servicios van como están escritos.
- **Íconos con `icono()`**, nunca emojis: cada aparato dibuja un emoji distinto
  y con sus colores. "Anular" y la cruz van en tinta tenue y se ponen rojos al
  tocarlos; en rojo fijo, en cada fila, eran lo que más se veía.
- Nada de letra más chica que 12px (`--fs-xs`): la tablet se mira a un brazo.
- **Una lista larga se lee en renglones y se cambia en un panel aparte**
  (`abrirPanel()` y `elegirRapido()` en `auth.js`, el CSS en components.css):
  el catálogo de Admin y Valores y comisiones de Sueldos. Nada de casilleros
  abiertos en la lista ni de un "Editar todos": con la tabla entera editable, un
  toque sin querer cambiaba un precio. Lo de a muchos es "Elegir varios" —subir
  precios, mover de categoría, poner un %— y siempre con la previa antes. Subir
  precios va en UN pedido (`PUT /api/items/lote`): se guardan todos o ninguno.

## El papel impreso

80 mm, ESC/POS, **48 columnas exactas** (576 puntos ÷ 12 de la Font A). Se manda
a la app RawBT por el esquema `rawbt:base64,...`, que es una **navegación**: si
el aparato no tiene RawBT instalado, se va de la página. Por eso en facturar se
imprime siempre DESPUÉS de guardar y limpiar la pantalla.

Un solo generador, `static/escpos.js`, compartido por la vista de impresión y
por facturar. No duplicarlo: si hay dos, un día el papel que sale al cobrar dice
algo distinto del que sale al reimprimir.

Nada se recorta por la derecha si es un número. Un nombre cortado se ve; un
precio o un porcentaje cortado se lee como si fuera otro. Ya pasó: "Cliente
frecuente -10%" salía "-1" y el papel decía 1% en vez de 10%.

## Migraciones

`migrar()` en `main.py` corre al arrancar: agrega columnas que falten con
`ALTER TABLE ... ADD COLUMN`, que anda igual en SQLite y en PostgreSQL. No hay
Alembic ni nada parecido. Toda columna nueva se agrega ahí, y toda migración
tiene que poder correr muchas veces sin romper nada.

Para migrar DATOS (no esquema), dejar una marca en la tabla `config` para que
corra una sola vez; si no, cada reinicio le pisa al usuario lo que haya editado
a mano después.

**Las listas configurables se editan donde están.** Las cinco viven en
`static/js/listas.js` con un solo dibujante: fila editable, lo nuevo arriba y los
rótulos de esa primera fila haciendo de encabezado de las columnas. Lo usan Admin
y el panel que abre el lapicito al lado de cada desplegable en facturar, para no
tener que irse de un cobro a medio hacer. **Si son dos dibujantes, un día se
agrega un campo en Admin y el panel sigue sin pedirlo.**

Renombrar arrastra o no según qué sea el nombre: los tipos de egreso, los alias
y las formas de pago son una CLASIFICACIÓN y se arrastran a lo ya cargado (si no,
la caja muestra dos renglones para lo mismo); los descuentos y los ajustes por
ítem son lo que se le DIJO al cliente y salieron impresos, así que no se tocan
hacia atrás.

**"Efectivo" y "Transferencia" no se renombran ni se borran.** No son dos
opciones de una lista: el arqueo suma comparando `pago.forma_pago == "Efectivo"`
y facturar guarda ese texto exacto al cobrar. Sin ellas los pagos salen con la
forma vacía y el arqueo dice que hay más plata de la que hay, sin avisar. Por eso
`FORMAS_FIJAS` en `main.py` y el candado en la lista.

**El historial se pide de a páginas.** `/api/comprobantes` no devuelve todo: se
le pasa ventana de fechas, búsqueda, filtro, orden y `limite`/`offset`, y
contesta `{comprobantes, total, total_sin_filtros, deuda_total}`. La pantalla
arranca en los últimos 30 días y salta sola a "Todo" cuando escribís en el
buscador, porque buscar un servicio de hace dos años es justo para lo que se usa.
Ordenar y filtrar los hace el servidor: hacerlo sobre lo que está dibujado
pondría arriba el más caro de los primeros 60 y no el más caro de todos.

Ordenar por fecha o por número se resuelve en SQL. **"Con deuda", "convertidos",
"sin convertir" y ordenar por monto, no**: el saldo sale de
`estado_comprobante()`, que recorre las líneas con `precio_con_ajuste()` y los
redondeos de las dos listas, y escribir esa cuenta también en SQL sería tener dos
versiones de la cuenta de la plata. Esos casos traen lo que pasó los filtros de
SQL y calculan en Python, como antes. Si alguna vez hay que acelerarlos, la
salida NO es reescribir la cuenta en SQL: es guardar el total en una columna al
crear y al cobrar.

## Caché del navegador

Sin `Cache-Control`, el navegador no pregunta si el archivo cambió: adivina. En
la tablet, que queda abierta días, eso significaba seguir usando el CSS y el JS
de la semana pasada. **Esto explicaba dos quejas que parecían bugs distintos**
("el modo oscuro se buguea" y "va lento"): el local nunca estaba corriendo los
arreglos. Hoy el middleware manda `no-cache` a las páginas, el CSS y el JS
(guardalo pero preguntá siempre, y el ETag contesta 304 vacío), y un año a las
tipografías y el ícono.

**Y es una app instalable (PWA).** El service worker guarda las pantallas, el
CSS, el JS y los íconos para que abran rápido con el internet del local, y no
toca NUNCA `/api/`: turnos, caja y pagos van siempre al servidor. Sin conexión
la pantalla abre igual, sin datos y con un cartel arriba; no es una app offline.

Lo que hace que no vuelva el problema de arriba es la versión. `/sw.js` no es un
archivo: lo arma `pwa.py` al arrancar, con un hash de TODO `static/` adentro.
Cambia una coma de un CSS, cambia el hash, el navegador ve un `sw.js` distinto,
baja todo de cero a una caché nueva y borra la vieja; un deploy que solo toca el
backend no baja nada. Toma el control solo (`skipWaiting`) y la versión nueva
entra al cambiar de pantalla. Facturar, que queda abierta todo el día, pregunta
cada media hora y, con una versión nueva, muestra el cartel y **se recarga sola**
apenas queda unos segundos sin ticket a medias ni cartel abierto
(`data-avisar-version` en el `<body>`): recargar en cualquier momento podría
cortar un cobro, y el papel sale unos segundos después de limpiar.

**Una pantalla nueva va en `PANTALLAS` de `main.py`**, que arma las rutas y la
lista que se guarda, y lleva en el `<head>` el bloque del manifest y `pwa.js`.
`tests/test_pwa.py` controla las dos cosas y que cada archivo de la lista
exista: si uno falla, el service worker no se instala.

En iPhone/iPad la app instalada guarda su sesión aparte de Safari: hay que
loguearse una vez adentro. Se instala desde Compartir → "Agregar a inicio".

## Cómo verificar antes de dar algo por terminado

No alcanza con que compile. Lo que se usa acá, de menor a mayor:

1. **Levantar el servidor y pegarle a la API de verdad.** Los cálculos de plata
   se comprueban con números, no leyendo el código.
2. **Playwright contra la app real**, mirando también que no haya errores de
   JavaScript en consola.
3. **Comparación byte a byte del papel** cuando se toca la impresión: se genera
   con el código viejo y con el nuevo sobre los mismos comprobantes y no puede
   salir un byte distinto.
4. **Comparación píxel a píxel** cuando el cambio es un refactor que no debería
   cambiar nada: capturas completas antes y después, en tema claro y oscuro.

**Las suites versionadas corren en cada PR** (`.github/workflows/tests.yml`):

```bash
pytest tests/test_plata.py           # la aritmética de plata del backend
pytest tests/test_backup.py          # que el backup JSON vuelva entero al restaurarlo
pytest tests/test_anulaciones.py     # quién puede anular plata y qué queda escrito
pytest tests/test_cobro_repetido.py  # que un cobro reintentado no cobre dos veces, y la seña de cada negocio
pytest tests/test_reparto.py         # que el reparto de depilación cuente la seña como entró
pytest tests/test_sueldos_valores.py # valor hora de cada una, comisión de cada servicio y los códigos
pytest tests/test_sueldos_horario.py # el horario en tandas y la duración de cada trabajo
pytest tests/test_sueldos_pagos.py   # pagar hasta un día, mixto, adelantos y productos
pytest tests/test_caja_privados.py   # lo que el empleado ve de los egresos privados en su caja
pytest tests/test_pwa.py             # que la app instalable guarde lo justo y cambie de versión
node --test "tests/escpos/**/*.test.js"   # el papel, byte a byte contra los golden
```

`tests/test_plata.py` llama las funciones de `main.py` derecho, sin levantar el
servidor: `calcular_transfer`, `precio_con_ajuste`, `estado_comprobante`,
`sena_saldado` y `base_facturada`. Los comprobantes y los pagos se arman con
`SimpleNamespace`, así que **un campo nuevo en un modelo hay que agregarlo
también ahí**, o el test revienta con un AttributeError que no es un bug.

`tests/test_backup.py` llena una base con todas las columnas de todos los
modelos, la exporta con `armar_backup()`, la restaura y compara fila por fila.
**Una columna nueva hay que sumarla a `armar_backup()` y a `restaurar_backup.py`**:
si no, este test falla diciendo cuál.

`tests/test_anulaciones.py` y `tests/test_cobro_repetido.py` levantan la app: usan `TestClient` y
reemplaza `get_db` por una base nueva y `usuario_actual` por el rol que cada
test quiere probar. Los permisos se prueban POR HTTP a propósito: `solo_dueno`
es un `Depends`, así que llamando la función derecho el 403 no corre y el test
no probaría nada. Por eso `httpx` está en `requirements-dev.txt` (lo usa
`TestClient` por abajo) y no en `requirements.txt`.

Los de `tests/escpos/` comparan el papel contra un `.bin` de referencia. Cuando
un cambio mueve el papel A PROPÓSITO se regeneran con
`node tests/escpos/generar-golden.js` y se mira el `git status`: los golden que
no tendrían que haberse movido tienen que seguir sin aparecer. Un caso nuevo se
agrega con su fixture y una línea en `CASOS`, en `tests/escpos/config.js`.

Las pruebas de una sola vez —levantar el servidor, Playwright, comparar
capturas— no se versionan: van al scratchpad de la sesión.

**Y hay dos barredores de pantallas**, que no son pruebas que pasan o fallan sino
listas de sospechas para mirar. `revisar_pantallas.py` lee el código y busca un
botón que no está conectado a nada, un id que el JS pide y no existe y un link a
una ruta que no es. `revisar_pantallas.js` abre las diez pantallas en un
navegador y busca lo que no se puede saber leyendo: algo con `hidden` que igual
se ve, un id repetido de verdad en el DOM, un error de consola y una pantalla
que desborda a lo ancho en el celular. Los usa el agente `revisor-pantallas`,
que después mira a mano lo que ninguna máquina ve —dos formas de hacer lo mismo,
un control que dice una cosa y hace otra— y trae una lista sin arreglar nada.

Cuando una prueba falla, **primero preguntarse si está mal la prueba**. En este
proyecto la mayoría de las fallas fueron eso: un puerto viejo, una contraseña
cambiada, un dato de prueba que ya no existía. Corregir la prueba, no el código,
cuando el que se equivocó fue el test.

## Idioma

Todo en castellano rioplatense: los nombres de las variables y funciones, los
comentarios, los mensajes de commit y lo que se le muestra al usuario.

### Cómo se le escribe al usuario

**La pantalla no explica: se usa.** Un renglón de texto solo se gana el lugar si
evita una equivocación en el momento de hacer algo —que unificar dos empleados
no se deshace, que un día suelto se carga desde la agenda y no desde Admin— y
entra en una línea. Todo lo demás se va: lo que describe qué es una pantalla
("Lo que entró, lo que salió y cuántos tickets se emitieron" arriba de un
resumen), lo que cuenta cómo está armada la app por dentro, y lo que los
rótulos, los números o el botón ya dicen.

Dos lugares donde el texto sí rinde, y son los únicos: el **cartel** antes de
algo que mueve plata y no es lo de todos los días, con la cuenta hecha, y el
**estado vacío**, que contesta por qué no hay nada. Un cartel que sale en cada
cobro se acepta sin leer: ahí el que confirma es el botón, que dice cuánto y
cómo. Los carteles son de la app (`preguntar()`, o `confirmar()` para un mensaje
escrito como confirm: el primer párrafo es el título), con el verbo en el botón
—"Borrar", "Agendar igual"— y no "Aceptar"; y anular es UNO solo, con la pregunta
y el motivo juntos (`pedirMotivo()`). Un aviso dice las excepciones que hay, no que no hay
ninguna: "Menos Carolina, que cobra la suya" sirve; "ninguna tiene una hora
propia" es un renglón para decir que no pasa nada.

Lo que hay que explicar va en un comentario, que lo lee el que toca el código, o
en el mensaje de commit. En la pantalla no.

## Comentarios en el código

Regla: el código se explica solo. Un comentario existe solo si dice algo que el
código no dice.

Permitido:
- Una línea arriba de una función que no es obvia, diciendo qué hace.
- El porqué de algo que parece un error o una decisión rara.
- Un caso borde que no se ve leyendo.

Prohibido:
- Historia: "antes pasaba X", "se arregló porque", "ahora usamos Y en vez de Z".
  Eso va en el commit.
- Repetir lo que dice el nombre de la función o la línea de abajo.
- Comentarios de más de 3 líneas. Si hace falta más, la función hace dos cosas:
  partila.
- Comentar cada paso de una función.

Mal:

    # Antes el descuento se aplicaba en los pagos y daba mal el total,
    # por eso ahora lo calculamos acá sobre el comprobante completo.
    # Calculamos el descuento del 10%
    descuento = total * 0.10

Bien:

    # El descuento va sobre el comprobante, no sobre cada pago
    descuento = total * 0.10

Antes de terminar una tarea, revisá los comentarios que agregaste y borrá los
que no cumplan esto.

## Seguridad

El repositorio es **público**. Nada secreto puede estar en el código.

La clave que firma los tokens sale de `SECRET_KEY` o, si no está, de una al azar
guardada en la base. Es la contraseña maestra en los hechos: con ella se fabrica
un token de dueño sin saber ninguna contraseña. Nunca poner un valor por defecto
en el código — ya pasó, y la app andaba perfecto igual, así que nada avisaba.

Las contraseñas de fábrica de `seed_datos.py` también son públicas: el sistema
detecta quién sigue usando una y lo avisa con un cartel que no se puede cerrar.

**Hay un hook que frena un commit con una contraseña de base adentro.** Está en
`.githooks/pre-commit` y mira solo las líneas que AGREGA el commit, así que un
archivo que ya tiene un ejemplo no molesta cada vez que se lo toca. Deja pasar
los placeholders (`postgresql://usuario:contrasena@host:puerto/base`), las
variables (`$DATABASE_URL`, `${VAR}`, `<tu-password>`) y las bases locales
(`localhost`, `127.0.0.1`), que no son secreto.

Los hooks no viajan con el clon: en cada copia nueva hay que hacerlo una vez.

```bash
git config core.hooksPath .githooks
```

Alcanza con correrlo en el repo principal; los worktrees comparten esa config.

Existe porque la contraseña de producción ya estuvo **a un commit** de entrar,
pegada encima de los placeholders de `backup/instalar_tarea.ps1`, que es un
archivo versionado. No se pusheó de casualidad —quedó en un stash— y una
casualidad no es un control. Si el hook te frena y el dato es de verdad, va en
`~/.salon_ivana/config.txt` (la tarea de Windows) o en un secret del repo
(el workflow de backup); nunca en un archivo versionado.

Arriba de eso está prendido el **secret scanning con push protection** de
GitHub, que rechaza el push en el servidor. El hook puede faltar en un clon;
eso no.

## Estudio de uso

Para el rediseño se mira cómo se usan las pantallas con **Microsoft Clarity**, un
tiempo y después se saca. Se prende con la variable `CLARITY_ID` en Railway y se
apaga borrándola: sin ella `/clarity.js` viene vacío y no se carga nada, que es
lo que pasa en cualquier copia local. Lo pide `auth.js`, así que el login no se
graba.

Graba la pantalla de un local donde hay nombres de clientas y montos, así que va
**todo enmascarado**: el script le pone `data-clarity-mask` a la página entera,
aunque en el panel de Clarity alguien cambie el modo. Lo único que se le manda
aparte es el rol, para separar lo que hace la dueña de lo que hace el empleado.
El enmascarado tapa la pantalla pero **no la URL**, que se graba entera: ningún
dato de una clienta va en una URL. Por eso la ficha le pasa el nombre a Facturar
por `sessionStorage` y no con `?cliente=`; los ids sí pueden ir. El id del
proyecto se valida antes de escribirlo adentro del script, y `tests/test_clarity.py`
controla todo esto.

## Al terminar un cambio

Commit en castellano explicando **por qué**, no qué (el diff ya dice qué), y
push a `main`. El deploy en Railway es automático.

Acá sí va la historia: qué pasaba antes, con qué caso se encontró el bug y qué
números daba. Es lo que se busca cuando se pregunta "¿por qué cambió esto?", y es
justo lo que no tiene que estar en el comentario. Un título de una línea y dos o
tres párrafos alcanzan; si hace falta más, probablemente sean dos commits.
