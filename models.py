from sqlalchemy import Column, Integer, String, Boolean, DateTime, ForeignKey, Numeric
from sqlalchemy.orm import relationship
from datetime import datetime, timezone, timedelta
from database import Base

# ---------- Huso horario ----------

def fecha_hora_now_utc():
    return datetime.now(timezone.utc)

def hora_argentina(dt):
    return dt - timedelta(hours=3)

class Item(Base):
    """Cada cosa vendible: servicio, producto o servicio de peluqueria."""
    __tablename__ = "items"
    id = Column(Integer, primary_key=True)
    categoria = Column(String, nullable=False, index=True)
    nombre = Column(String, nullable=False)
    precio = Column(Integer, nullable=False)
    precio_transfer = Column(Integer, default=0)   # calculado: efectivo redondeado a transferencia
    es_producto = Column(Boolean, default=False)
    # Trabajo que se paga por comisión: el 40% de lo que salió en efectivo con su
    # ajuste de línea. Va en el ítem y no en el comprobante porque es una
    # propiedad del trabajo ("un corte se paga a comisión"), no de la venta.
    es_comision = Column(Boolean, default=False)
    # El porcentaje que paga, que es de cada servicio: un color lleva tres horas
    # y un flequillo diez minutos. Sin `es_comision` no paga nada.
    comision_pct = Column(Integer)
    # Trabajo de depilación: esas líneas no pagan comisión, se reparten. Va en el
    # ítem y no en el nombre de la categoría, que se renombra desde Admin: la
    # cuenta de la plata no puede depender de un texto.
    es_depilacion = Column(Boolean, default=False)
    # Cuánto dura un trabajo, en minutos. Es lo que se le descuenta a las horas
    # del día cuando la empleada no puso otra cosa: ese rato ya lo paga la comisión.
    duracion_min = Column(Integer)
    stock_actual = Column(Integer, default=0)   # solo aplica a productos
    stock_minimo = Column(Integer, default=0)
    activo = Column(Boolean, default=True)

class Venta(Base):
    """Cabecera de una venta (puede tener varias lineas)."""
    __tablename__ = "ventas"
    id = Column(Integer, primary_key=True)
    fecha = Column(DateTime, default=fecha_hora_now_utc)
    forma_pago = Column(String)
    alias = Column(String)        # alias de transferencia (opcional)
    cliente = Column(String)      # nombre del cliente (opcional)
    peluquero = Column(String)    # quién atendió (opcional)
    total = Column(Integer, default=0)
    lineas = relationship("VentaLinea", back_populates="venta", cascade="all, delete-orphan")

class VentaLinea(Base):
    __tablename__ = "venta_lineas"
    id = Column(Integer, primary_key=True)
    venta_id = Column(Integer, ForeignKey("ventas.id"), nullable=False)
    item_id = Column(Integer, ForeignKey("items.id"))
    nombre = Column(String)        # snapshot del nombre al momento de la venta
    cantidad = Column(Integer, default=1)
    precio_unit = Column(Integer)  # snapshot del precio
    dificultad = Column(Boolean, default=False)
    subtotal = Column(Integer)
    venta = relationship("Venta", back_populates="lineas")

class Egreso(Base):
    __tablename__ = "egresos"
    id = Column(Integer, primary_key=True)
    # Correlativo para nombrar un egreso en voz alta ("el 47"). Nullable porque
    # los que ya estaban se numeran una vez en migrar().
    numero = Column(Integer, index=True)
    fecha = Column(DateTime, default=fecha_hora_now_utc)
    tipo = Column(String)
    concepto = Column(String)
    monto = Column(Integer)
    forma_pago = Column(String)
    notas = Column(String)
    # Egreso que el empleado no ve. La dueña anota el alquiler y los sueldos en
    # la misma pantalla que todo lo demás, pero eso no es asunto de quien atiende:
    # ni aparece en su lista ni entra en los totales de su caja.
    privado = Column(Boolean, default=False)
    # El pago a la ayudante de la jornada de depilación. `empleado_id` lo ata a
    # la persona cuando es del salón, para que el aviso le aparezca en su sueldo
    # sin buscarla por el nombre escrito.
    ayudante = Column(Boolean, default=False)
    # El alquiler de la máquina de depilar. Marcado acá y no por el texto del
    # tipo: renombrarlo haría que la pantalla ofrezca cargarlo de nuevo y el
    # reparto saldría con la máquina dos veces.
    maquina = Column(Boolean, default=False)
    # Gasto de la depilación: solo estos entran en la resta del reparto, no los
    # egresos del día. Uno de peluquería le bajaría la mitad a quien la lleva.
    depilacion = Column(Boolean, default=False)
    empleado_id = Column(Integer, ForeignKey("empleados.id"), index=True)
    # De qué sesión es este gasto. La fecha sigue siendo la del día en que salió
    # la plata, que es lo que mira la caja; de qué reparto se resta lo dice esto.
    sesion_id = Column(Integer, ForeignKey("sesiones_depilacion.id"), index=True)
    # Una anulacion no borra la fila: la marca. Asi el arqueo del dia puede
    # explicar que paso en vez de simplemente dar otro numero.
    anulado = Column(Boolean, default=False)
    # Quien anulo, por que y cuando. El motivo es obligatorio: una anulacion
    # sin explicacion es exactamente el agujero que esto viene a tapar.
    anulado_por = Column(String)
    anulado_motivo = Column(String)
    anulado_en = Column(DateTime)

class SesionDepilacion(Base):
    """Una jornada de depilación: se abre, se trabaja uno o varios días, se cierra.

    La unidad de la plata es la sesión y no el día: con el día, los gastos
    cargados todos juntos caen sobre uno solo y la máquina desaparece del reparto.
    Lo que entra se MARCA al cargarlo (`sesion_id`) y no se deduce de la fecha.
    """
    __tablename__ = "sesiones_depilacion"
    id = Column(Integer, primary_key=True)
    numero = Column(Integer, index=True)              # para nombrarla: "Sesión 7"
    # Quién la lleva, que es de quien es la mitad. Se elige al abrirla: deducirlo
    # de quién facturó más alcanza hasta el día que la que lleva la sesión se
    # olvida de ponerse en un ticket.
    empleado_id = Column(Integer, ForeignKey("empleados.id"), index=True)
    abierta = Column(DateTime, default=fecha_hora_now_utc)
    cerrada = Column(DateTime)                        # NULL = sigue abierta
    # El reparto de esta sesión se cuenta sobre la lista de efectivo, que es la
    # regla con la que se liquidó: una cuenta ya cobrada no se vuelve a calcular
    # con otra fórmula.
    reparto_efectivo = Column(Boolean, default=False)
    notas = Column(String)
    empleado = relationship("Empleado")

class CorreccionSesion(Base):
    """Lo que se le tocó a una sesión DESPUÉS de haberla cerrado.

    Reabrirla para sacarle un ticket cambia la mitad que le toca a la empleada,
    y lo que ya cobró no. Cada movimiento queda acá con la parte de antes y la
    de después.
    """
    __tablename__ = "correcciones_sesion"
    id = Column(Integer, primary_key=True)
    sesion_id = Column(Integer, ForeignKey("sesiones_depilacion.id"), index=True)
    fecha = Column(DateTime, default=fecha_hora_now_utc)
    usuario = Column(String)
    detalle = Column(String, nullable=False)
    parte_antes = Column(Integer)
    parte_despues = Column(Integer)

class FormaPago(Base):
    __tablename__ = "formas_pago"
    id = Column(Integer, primary_key=True)
    nombre = Column(String, nullable=False, unique=True)
    activo = Column(Boolean, default=True)

class Usuario(Base):
    __tablename__ = "usuarios"
    id = Column(Integer, primary_key=True)
    usuario = Column(String, unique=True, nullable=False)
    salt = Column(String, nullable=False)
    hash = Column(String, nullable=False)
    rol = Column(String, default="empleado")  # "dueno" o "empleado"

class Empleado(Base):
    """Quién trabaja en el local.

    Es una tabla y no una de las listas configurables porque de acá cuelga
    plata: las horas y las comisiones apuntan a un empleado. No se borran, se
    desactivan: las liquidaciones viejas tienen que poder leerse.
    """
    __tablename__ = "empleados"
    id = Column(Integer, primary_key=True)
    nombre = Column(String, unique=True, nullable=False)
    activo = Column(Boolean, default=True)
    # Lo que cobra la hora. NULL = todavía no se puso, y es nullable y no 0
    # porque 0 es válido: alguien que cobra solo comisión.
    valor_hora = Column(Integer)
    # Un monto fijo por semana de sábado a viernes, que se suma cada viernes.
    fijo_semanal = Column(Integer)
    fijo_desde = Column(String)     # el sábado de la semana en que se le puso: antes no rige
    # El código con el que abre su sueldo, con hash y sal como las contraseñas:
    # la base entera se descarga en cada backup.
    pin_salt = Column(String)
    pin_hash = Column(String)
    # El código a la vista, para que la dueña lo tenga a mano si se olvida. Los
    # viejos solo tienen el hash: se completa la próxima vez que la empleada entra.
    codigo = Column(String)
    # A quién se le paga sueldo: la que no cobra no aparece para pagar ni para entrar.
    cobra_sueldo = Column(Boolean, default=False)

class TipoEgreso(Base):
    __tablename__ = "tipos_egreso"
    id = Column(Integer, primary_key=True)
    nombre = Column(String, unique=True, nullable=False)
    activo = Column(Boolean, default=True)
    # Tipo reservado para la dueña ("Alquiler", "Sueldo"): no se le ofrece al
    # empleado y, cuando la dueña lo elige, el egreso nace privado sin que haya
    # que acordarse de tildar nada.
    privado = Column(Boolean, default=False)

class Config(Base):
    __tablename__ = "config"
    clave = Column(String, primary_key=True)
    valor = Column(String)

class FondoCaja(Base):
    """Fondo inicial de caja por día. La fecha es un ISO 'YYYY-MM-DD'.
    Si un día no tiene fila, se arrastra el último fondo cargado (ver get_fondo_dia)."""
    __tablename__ = "fondo_caja"
    fecha = Column(String, primary_key=True)   # 'YYYY-MM-DD'
    monto = Column(Integer, default=0)

class Alias(Base):
    __tablename__ = "alias_transferencia"
    id = Column(Integer, primary_key=True)
    nombre = Column(String, unique=True, nullable=False)
    activo = Column(Boolean, default=True)

class Cliente(Base):
    __tablename__ = "clientes"
    id = Column(Integer, primary_key=True)
    nombre = Column(String, nullable=False, index=True)
    telefono = Column(String)              
    alias = Column(String)                 
    notas = Column(String)
    direccion = Column(String)
    dni = Column(String)                 
    activo = Column(Boolean, default=True)
    creado = Column(DateTime, default=fecha_hora_now_utc)

class Turno(Base):
    """Turnos / citas agendadas."""
    __tablename__ = "turnos"
    id = Column(Integer, primary_key=True)
    fecha = Column(String, nullable=False, index=True)   # 'YYYY-MM-DD'
    hora = Column(String, nullable=False)                 # 'HH:MM'
    cliente_id = Column(Integer, ForeignKey("clientes.id"))   # opcional: vínculo al cliente registrado
    cliente = Column(String, nullable=False)
    servicio = Column(String, nullable=False)
    peluquero = Column(String)                            # opcional
    notas = Column(String)                                # opcional
    activo = Column(Boolean, default=True)
    # Cuánto dura, en minutos: en la grilla por columnas el largo del bloque es
    # lo que dice si una franja está libre.
    duracion_min = Column(Integer, default=30)

class HorarioEmpleado(Base):
    """El horario fijo de cada quien, por día de la semana.

    Una fila por tramo: la que corta al mediodía lleva dos del mismo día, y sin
    fila ese día no trabaja. No es lo que se PAGA: eso se declara en Sueldos.
    """
    __tablename__ = "horarios_empleado"
    id = Column(Integer, primary_key=True)
    empleado_id = Column(Integer, ForeignKey("empleados.id"), nullable=False, index=True)
    dia_semana = Column(Integer, nullable=False)     # 0=lunes … 6=domingo, como Python
    desde = Column(String, nullable=False)           # 'HH:MM'
    hasta = Column(String, nullable=False)           # 'HH:MM'
    empleado = relationship("Empleado")

class ExcepcionHorario(Base):
    """El horario de un día puntual, que le gana al fijo.

    `desde`/`hasta` en NULL es "ese día no viene": un dato, no un agujero. En la
    grilla hay que poder distinguirlo de "nadie cargó nada".
    """
    __tablename__ = "excepciones_horario"
    id = Column(Integer, primary_key=True)
    empleado_id = Column(Integer, ForeignKey("empleados.id"), nullable=False, index=True)
    fecha = Column(String, nullable=False, index=True)   # 'YYYY-MM-DD'
    desde = Column(String)                                # NULL = no viene
    hasta = Column(String)
    motivo = Column(String)
    # Quién lleva ese día, para el lunes de depilación. Se guarda en todas las
    # filas de la fecha porque se escriben juntas al abrir el día, y así la
    # pregunta "¿de quién es este lunes?" se contesta leyendo cualquiera.
    a_cargo = Column(String)
    empleado = relationship("Empleado")

class NotaDiaria(Base):
    """Notas internas del día en agenda."""
    __tablename__ = "notas_diarias"
    id = Column(Integer, primary_key=True)
    fecha = Column(String, nullable=False, index=True)
    texto = Column(String, nullable=False)
    creada = Column(DateTime, default=fecha_hora_now_utc)
    activo = Column(Boolean, default=True)

class MovimientoStock(Base):
    """Log de cada cambio de stock."""
    __tablename__ = "movimientos_stock"
    id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("items.id"), nullable=False)
    fecha = Column(DateTime, default=fecha_hora_now_utc)
    tipo = Column(String, nullable=False)
    antes = Column(Integer)
    despues = Column(Integer)
    cambio = Column(Integer)
    motivo = Column(String)
    usuario = Column(String)

class Comprobante(Base):
    """Ticket o presupuesto. El campo 'tipo' los diferencia."""
    __tablename__ = "comprobantes"
    id = Column(Integer, primary_key=True)
    tipo = Column(String, nullable=False)        # "ticket" o "presupuesto"
    numero = Column(Integer, nullable=False)
    # Cuándo se HIZO el servicio. Es la fecha que manda para la caja y los reportes.
    fecha = Column(DateTime, default=fecha_hora_now_utc)
    # Cuándo se CARGÓ. Solo difiere de `fecha` cuando se anota un servicio de un
    # día anterior, y de ahí sale el "Anotado el x/x" del papel.
    cargado = Column(DateTime, default=fecha_hora_now_utc)
    cliente_id = Column(Integer, ForeignKey("clientes.id"))  # opcional (puede ser None: mostrador)
    cliente_nombre = Column(String)               # snapshot del nombre al momento
    peluquero = Column(String)                    
    total_lista = Column(Integer, default=0)    # total a precio de lista (sin descuento)
    extra_dificultad = Column(Integer, default=0)   # total del extra por dificultad (snapshot)
    descuento_pct = Column(Integer, default=0)       # % de descuento aplicado al comprobante
    descuento_nombre = Column(String)                # snapshot del nombre del descuento
    forma_pago = Column(String)                      # snapshot de la forma de pago
    mostrar_motivo = Column(Boolean, default=False)  # si se imprime el motivo
    convertido_de = Column(Integer, ForeignKey("comprobantes.id"))  # si vino de un presupuesto
    # Comprobante de depilación: TODAS sus líneas lo son. Se guarda acá y no se
    # deduce de las líneas porque de esta marca cuelga cada lista paginada, y
    # preguntarlo con un join por fila es la diferencia entre que abra o no.
    depilacion = Column(Boolean, default=False)
    # La sesión de depilación a la que pertenece, puesta al crearlo.
    sesion_id = Column(Integer, ForeignKey("sesiones_depilacion.id"), index=True)
    # La que manda la pantalla al cobrar: un reintento con la misma clave
    # devuelve este comprobante en vez de crear otro.
    clave = Column(String, unique=True, index=True)
    activo = Column(Boolean, default=True)
    # Quien anulo, por que y cuando. El motivo es obligatorio: una anulacion
    # sin explicacion es exactamente el agujero que esto viene a tapar.
    anulado_por = Column(String)
    anulado_motivo = Column(String)
    anulado_en = Column(DateTime)
    cliente = relationship("Cliente")
    lineas = relationship("ComprobanteLinea", back_populates="comprobante", cascade="all, delete-orphan")
    extras = relationship("ComprobanteExtra", back_populates="comprobante", cascade="all, delete-orphan")

class ComprobanteLinea(Base):
    __tablename__ = "comprobante_lineas"
    id = Column(Integer, primary_key=True)
    comprobante_id = Column(Integer, ForeignKey("comprobantes.id"), nullable=False)
    item_id = Column(Integer, ForeignKey("items.id"))
    nombre = Column(String)            # snapshot del nombre
    cantidad = Column(Integer, default=1)
    precio_unit = Column(Integer)      # snapshot del precio transferencia (precio de referencia)
    precio_efectivo = Column(Integer)  # snapshot del precio efectivo de catálogo (para el descuento)
    # Ajuste de ESTA línea, POR UNIDAD y con signo. Porcentaje O monto, nunca los
    # dos. Los precios de arriba quedan como el catálogo los tenía, así el ticket
    # muestra "precio de lista → precio ajustado".
    ajuste_pct = Column(Integer, default=0)
    ajuste_monto = Column(Integer, default=0)
    ajuste_nombre = Column(String)     # snapshot del motivo ("Fidelidad", "Pelo largo"...)
    # Foto de Item.es_depilacion al facturar: el reparto de una sesión ya pagada
    # no puede cambiar porque alguien destilde la marca del ítem en Admin.
    es_depilacion = Column(Boolean, default=False)
    # Ya no se usa: el extra por dificultad se sacó. Queda la columna para que los
    # comprobantes viejos sigan mostrando el mismo total que el día que se cobraron.
    dificultad = Column(Boolean, default=False)
    subtotal = Column(Integer)
    comprobante = relationship("Comprobante", back_populates="lineas")

class ComprobanteExtra(Base):
    """Cargo suelto del comprobante (traslado, producto que se lleva, seña...).
    Se suma DESPUÉS de todos los descuentos: ni la diferencia entre listas ni el
    descuento de catálogo lo tocan. Siempre se imprime."""
    __tablename__ = "comprobante_extras"
    id = Column(Integer, primary_key=True)
    comprobante_id = Column(Integer, ForeignKey("comprobantes.id"), nullable=False)
    concepto = Column(String, nullable=False)
    monto = Column(Integer, nullable=False)
    comprobante = relationship("Comprobante", back_populates="extras")

class Pago(Base):
    """Un abono a un comprobante. Un comprobante puede tener varios (cuotas)."""
    __tablename__ = "pagos"
    id = Column(Integer, primary_key=True)
    comprobante_id = Column(Integer, ForeignKey("comprobantes.id"), nullable=False)
    fecha = Column(DateTime, default=fecha_hora_now_utc)
    monto = Column(Integer, nullable=False)      # lo que entró (a la caja)
    saldado = Column(Integer)                     # deuda (a precio transferencia) que cubre este pago
    forma_pago = Column(String)
    alias = Column(String)                       # si fue transferencia (opcional)
    desc_aplicado = Column(Integer, default=0)   # descuento en pesos de este abono (saldado - monto)
    # Si viene de aplicar una seña, la plata ya entró el día que se cobró: este
    # abono salda la cuenta pero no es plata del día. La caja lo saltea por el id
    # y no por el texto de la forma, que se puede tipear distinto.
    sena_id = Column(Integer, ForeignKey("senas.id"))
    # Quién lo cobró. Un cobro mal cargado se arregla preguntándole al que lo
    # cargó, y hasta ahora no quedaba anotado en ningún lado.
    usuario = Column(String)
    clave = Column(String, unique=True, index=True)   # como la del comprobante
    # Una anulacion no borra la fila: la marca. Asi el arqueo del dia puede
    # explicar que paso en vez de simplemente dar otro numero.
    anulado = Column(Boolean, default=False)
    # Quien anulo, por que y cuando. El motivo es obligatorio: una anulacion
    # sin explicacion es exactamente el agujero que esto viene a tapar.
    anulado_por = Column(String)
    anulado_motivo = Column(String)
    anulado_en = Column(DateTime)
    comprobante = relationship("Comprobante")

class Sena(Base):
    """Plata que la clienta deja adelantada, sin atarla a ningún ticket.

    No es un pago de un comprobante sino un saldo a su favor, así que no se
    pierde si no viene. Entra a la caja del día en que se cobra, y el abono que
    deja al usarla NO vuelve a contar como plata del día: ya entró.
    """
    __tablename__ = "senas"
    id = Column(Integer, primary_key=True)
    # Correlativo propio, como el de los egresos: sirve para nombrarla en voz
    # alta ("la seña 12") y para el papel que se lleva la clienta.
    numero = Column(Integer, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id"), nullable=False, index=True)
    fecha = Column(DateTime, default=fecha_hora_now_utc)
    monto = Column(Integer, nullable=False)
    forma_pago = Column(String)
    # En efectivo y cobrada con el 10% menos: vale lo que se le dijo, no lo que
    # entró. Solo las de antes: la seña en efectivo se cobra entera.
    con_descuento = Column(Boolean, default=False)
    # "pelu" o "depi": cada una salda solo los tickets de su negocio.
    negocio = Column(String, default="depi")
    alias = Column(String)
    notas = Column(String)
    comprobante_id = Column(Integer, ForeignKey("comprobantes.id"))   # NULL = sin usar
    anulada = Column(Boolean, default=False)
    usuario = Column(String)   # quien la cobro, no quien la anulo
    # Quien anulo, por que y cuando. El motivo es obligatorio: una anulacion
    # sin explicacion es exactamente el agujero que esto viene a tapar.
    anulado_por = Column(String)
    anulado_motivo = Column(String)
    anulado_en = Column(DateTime)
    cliente = relationship("Cliente")
    comprobante = relationship("Comprobante")

class Descuento(Base):
    """Catálogo de descuentos configurables. Se aplican al comprobante entero."""
    __tablename__ = "descuentos"
    id = Column(Integer, primary_key=True)
    nombre = Column(String, nullable=False)            # "Efectivo", "Jubilado", etc.
    porcentaje = Column(Integer, nullable=False)        # 10, 15, 20...
    mostrar_motivo = Column(Boolean, default=False)     # default de si se imprime el motivo
    activo = Column(Boolean, default=True)

class Liquidacion(Base):
    """Un pago de sueldo: lo trabajado hasta un día, o el reparto de una sesión.

    Es la foto: los totales se guardan calculados, así que anular un ticket viejo
    no cambia un sueldo ya pagado.
    """
    __tablename__ = "liquidaciones"
    id = Column(Integer, primary_key=True)
    empleado_id = Column(Integer, ForeignKey("empleados.id"), nullable=False, index=True)
    cerrada = Column(DateTime, default=fecha_hora_now_utc)
    # Informativos: de cuándo a cuándo terminó abarcando lo que entró. No definen
    # qué entra, eso lo define estar pendiente.
    desde = Column(String)                  # 'YYYY-MM-DD' argentino, o None
    hasta = Column(String)
    valor_hora = Column(Integer)            # el que regía al cerrar
    comision_pct = Column(Integer)          # ídem, por si algún día cambia
    minutos_total = Column(Integer, default=0)      # lo que declaró la empleada
    minutos_comision = Column(Integer, default=0)   # de trabajos a comisión
    minutos_pagados = Column(Integer, default=0)    # total - comisión, nunca < 0
    total_comisiones = Column(Integer, default=0)
    total_horas = Column(Integer, default=0)
    total = Column(Integer, default=0)
    notas = Column(String)
    # Los pagos de antes eran por semana, y uno hecho antes de que terminara la
    # dejaba abierta. Queda para leer los viejos: hoy se paga hasta un día.
    parcial = Column(Boolean, default=False)
    # Adelantos y productos que se restaron. `total` es lo que se le pagó:
    # comisiones + horas − descuentos.
    descuentos = Column(Integer)
    total_fijo = Column(Integer)            # lo del fijo por semana, si cobra uno
    # Se le corrió el `hasta` para atrás después de pagarlo: el que tenía, quién y por qué.
    hasta_original = Column(String)
    corregido_por = Column(String)
    corregido_motivo = Column(String)
    corregido_en = Column(DateTime)
    # El segundo egreso de un pago mixto: uno por forma, que el arqueo suma por forma.
    egreso2_id = Column(Integer, ForeignKey("egresos.id"))
    # El egreso que sale de este cierre, anotado solo: a mano, el día que se
    # olvide la caja dice que hay más plata de la que hay. Se guarda el id para
    # no anotarlo dos veces.
    egreso_id = Column(Integer, ForeignKey("egresos.id"))
    # La depilación se reparte en vez de pagar comisiones, así que la foto
    # necesita los dos números de esa cuenta. `recaudado` es la base del reparto,
    # no lo que se cobró.
    depilacion = Column(Boolean, default=False)
    sesion_id = Column(Integer, ForeignKey("sesiones_depilacion.id"), index=True)
    recaudado = Column(Integer)
    gastos = Column(Integer)
    empleado = relationship("Empleado")
    egreso = relationship("Egreso", foreign_keys=[egreso_id])

class MovimientoSueldo(Base):
    """Lo que se descuenta del próximo pago: un adelanto o un producto que se llevó.

    Pendiente hasta que un pago lo incluye (`liquidacion_id`). Se anula marcándolo,
    como un cobro: la plata vuelve a la caja y el producto al stock.
    """
    __tablename__ = "movimientos_sueldo"
    id = Column(Integer, primary_key=True)
    empleado_id = Column(Integer, ForeignKey("empleados.id"), nullable=False, index=True)
    tipo = Column(String, nullable=False)                # "adelanto" o "producto"
    fecha = Column(String, nullable=False, index=True)   # 'YYYY-MM-DD' argentino
    monto = Column(Integer, nullable=False)              # lo que se descuenta
    # El adelanto: cómo salió del cajón y sus egresos, dos si fue mixto. La forma
    # se guarda acá porque al anularlo los egresos se borran.
    forma_pago = Column(String)
    efectivo = Column(Integer)
    egreso_id = Column(Integer, ForeignKey("egresos.id"))
    egreso2_id = Column(Integer, ForeignKey("egresos.id"))
    # El producto, con el precio de lista de ese día al lado del que pagó.
    item_id = Column(Integer, ForeignKey("items.id"))
    nombre = Column(String)
    cantidad = Column(Integer)
    precio_lista = Column(Integer)
    liquidacion_id = Column(Integer, ForeignKey("liquidaciones.id"), index=True)
    usuario = Column(String)
    creado = Column(DateTime, default=fecha_hora_now_utc)
    clave = Column(String, unique=True, index=True)
    anulado = Column(Boolean, default=False)
    anulado_por = Column(String)
    anulado_motivo = Column(String)
    anulado_en = Column(DateTime)

class HoraTrabajada(Base):
    """Las horas de un día, cargadas por la empleada.

    En minutos y no en horas decimales: 7,5 y 7,50000001 son el mismo día de
    trabajo pero no el mismo número, y de acá sale plata.
    """
    __tablename__ = "horas_trabajadas"
    id = Column(Integer, primary_key=True)
    empleado_id = Column(Integer, ForeignKey("empleados.id"), nullable=False, index=True)
    fecha = Column(String, nullable=False, index=True)   # 'YYYY-MM-DD' argentino
    minutos = Column(Integer, default=0)
    # El horario de donde salen los minutos: una tanda, o dos con el descanso en
    # el medio. Los minutos se guardan igual porque son lo que se paga, y las
    # filas de antes de las tandas solo tienen eso.
    desde = Column(String)                               # 'HH:MM'
    hasta = Column(String)
    desde2 = Column(String)
    hasta2 = Column(String)
    desde3 = Column(String)
    hasta3 = Column(String)
    desde4 = Column(String)
    hasta4 = Column(String)
    # Marcado "no vine": sin horas y sin trabajos, pero dicho. Un día en blanco
    # puede ser que todavía no lo cargó.
    falta = Column(Boolean, default=False)
    # NULL = pendiente. Es lo único que decide si entra en el próximo cierre.
    liquidacion_id = Column(Integer, ForeignKey("liquidaciones.id"), index=True)
    cargado = Column(DateTime, default=fecha_hora_now_utc)

class TrabajoComision(Base):
    """Un trabajo a comisión, atado a la línea del comprobante de donde salió.

    La línea es la fuente: el trabajo entra en su lista porque el comprobante la
    nombra y el ítem está a comisión. Acá va lo que la línea no sabe —cuánto
    duró— y, al cerrar, la foto de la plata.
    """
    __tablename__ = "trabajos_comision"
    id = Column(Integer, primary_key=True)
    # Nullable: se atendió a alguien y no se facturó, y la empleada tiene que
    # poder cargarlo igual. El unique sigue valiendo para los que SÍ tienen
    # línea, que ni SQLite ni PostgreSQL cuentan los NULL como repetidos.
    linea_id = Column(Integer, ForeignKey("comprobante_lineas.id"), unique=True, index=True)
    empleado_id = Column(Integer, ForeignKey("empleados.id"), nullable=False, index=True)
    # Solo para los sueltos: de dónde sale la plata cuando no hay línea.
    item_id = Column(Integer, ForeignKey("items.id"))
    nombre = Column(String)                  # snapshot, por si el ítem se renombra
    cantidad = Column(Integer, default=1)
    fecha = Column(String)                   # 'YYYY-MM-DD' argentino
    minutos = Column(Integer, default=0)
    liquidacion_id = Column(Integer, ForeignKey("liquidaciones.id"), index=True)
    # Se llenan al cerrar; hasta entonces son None y lo pendiente se calcula en
    # vivo, así que corregir el comprobante corrige el número.
    base = Column(Integer)          # precio efectivo con ajuste, por la cantidad
    comision = Column(Integer)      # el porcentaje de esa base

class AjusteItem(Base):
    """Descuentos y recargos que se aplican a UNA línea, no al comprobante entero.
    Van con signo: negativo descuenta, positivo recarga. Cada ajuste guardado es
    de un tipo o del otro: si tiene monto, es en pesos; si no, es en porcentaje."""
    __tablename__ = "ajustes_item"
    id = Column(Integer, primary_key=True)
    nombre = Column(String, nullable=False)             # "Fidelidad", "Pelo largo"...
    porcentaje = Column(Integer, nullable=False)        # -10 descuenta, +15 recarga
    monto = Column(Integer, default=0)                  # -2000 descuenta $2000, +1500 recarga
    activo = Column(Boolean, default=True)