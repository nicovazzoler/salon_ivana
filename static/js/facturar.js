requireLogin(); pintarNav(); ajustarPorRol();
const $=s=>document.querySelector(s);
const fmt=n=>"$"+(n||0).toLocaleString("es-AR");
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let CATALOGO=[], DESCUENTOS=[], CLIENTES=[], ticket=[], NEGOCIO={};
let EMPLEADOS=[];               // los nombres que pueden aparecer en "Atendió"
let TIPOS_PRIVADOS=new Set();   // tipos de egreso que son privados siempre (vacío para el empleado)
// La forma arranca sin elegir en cada ticket: venía en Efectivo y se cobraba sin mirarla
let tipo="ticket", descPct=0, descNombre=null, formaPago="";
let totalActual=0;
let mxDeudaActual=0;
let totalEfActual=0;     // el mismo ticket entero en la lista de efectivo
let totalTrActual=0;     // y en la de transferencia
// Los mismos dos sin restar la seña: el mixto reparte con la proporción del ticket entero
let totalEfLista=0, totalTrLista=0;
let SENAS = [];          // las de peluquería que la clienta tiene libres
let formaAbono="efectivo";   // con qué deja la parte que paga hoy, cuando queda a cuenta
let vista="cats", catActual=null, grupoActual=null;
const ORDEN_VAR=["S","M","L","XL","Mayor XL"];
const ordenVar=v=>{const i=ORDEN_VAR.indexOf(v);return i<0?99:i;};
function parseNombre(nombre){
  const m=nombre.match(/^(.*?)\s*\(([^)]+)\)\s*$/);
  return m?{base:m[1].trim(),variante:m[2].trim()}:{base:nombre.trim(),variante:null};
}

function toast(m){const t=$("#toast");t.textContent=m;t.classList.add("show");setTimeout(()=>t.classList.remove("show"),2200);}

$("#btnGuardarEgreso").onclick=async()=>{
  const tipo=$("#egTipo").value.trim();
  const monto=parseInt($("#egMonto").value);
  if(!tipo || !monto){ toast("Completá tipo y monto"); return; }
  await authFetch("/api/tipos-egreso",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({nombre:tipo})});
  const fecha = ($("#egFecha") && $("#egFecha").value) || null;
  const r = await authFetch("/api/egresos",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({tipo, concepto:$("#egConcepto").value, monto,
                         forma_pago:$("#egPago").value, fecha})});
  if(!r.ok){ toast((await r.json().catch(()=>({}))).detail || "No se pudo"); return; }
  $("#egTipo").value=""; $("#egConcepto").value=""; $("#egMonto").value="";
  toast(fecha ? `Egreso registrado con fecha ${fecha.split("-").reverse().slice(0,2).join("/")}`
              : "Egreso registrado");
  avisoEgresoPrivado(); cargarEgresosHoy();
};

/* El casillero de la fecha se marca cuando tiene algo puesto, para que no quede
   una fecha vieja sin que se vea. */
if($("#egOtroDiaBox")){
  const caja = $("#egOtroDiaBox"), campo = $("#egFecha");
  const pintar = () => caja.classList.toggle("activo", !!campo.value);
  campo.addEventListener("change", pintar);
  $("#egBtnHoy").onclick = () => { campo.value = ""; caja.open = false; pintar(); };
}

/* Un egreso privado en EFECTIVO le deja el arqueo mal al empleado: la plata sale
   del cajón y él no ve el egreso. No se prohíbe, pero tiene que estar dicho
   antes de guardarlo. Sale del TIPO, así que se recalcula al tocar el tipo o la
   forma de pago; TIPOS_PRIVADOS llega vacío para el empleado. */
function avisoEgresoPrivado(){
  const caja = $("#egAvisoPrivado");
  if(!caja) return;
  const privado = TIPOS_PRIVADOS.has(($("#egTipo").value||"").trim().toLowerCase());
  const efectivo = ($("#egPago").value || "").toLowerCase() === "efectivo";
  caja.style.display = (privado && efectivo) ? "" : "none";
  if(privado && efectivo)
    caja.textContent = "Sale plata del cajón y el empleado no lo va a ver: al cerrar, "
                     + "su arqueo le va a dar de más por este monto.";
}
$("#egPago").addEventListener("change", avisoEgresoPrivado);
$("#egTipo").addEventListener("input", avisoEgresoPrivado);

async function cargarEgresosHoy(){
  const es=await (await authFetch("/api/egresos/dia")).json();
  const cont=$("#egresosHoy");

  /* El total del día va en el encabezado: si el bloque está cerrado, igual
     sabés cuánto salió sin abrirlo. */
  const total = es.reduce((a,e)=>a+e.monto, 0);
  $("#egresoResumen").textContent = es.length
    ? `${es.length} hoy · ${fmt(total)}`
    : "";

  if(es.length===0){ cont.innerHTML='<div class="muted">Todavía no salió plata hoy.</div>'; return; }
  cont.innerHTML='<div class="eg-tit">Egresos de hoy</div>';
  es.forEach(e=>{
    const row=document.createElement("div"); row.className="eg-row";
    const detalle=[e.concepto, e.forma_pago].filter(Boolean).join(" · ");
    // La dueña ve los suyos mezclados con los del local: sin la marca no hay
    // forma de saber cuál de los de hoy es el que el empleado no está viendo.
    const marca = e.privado ? '<span class="privado" title="El empleado no ve este egreso">privado</span>' : '';
    row.innerHTML=`
      <span class="hora">${e.numero ? "#"+e.numero+" · " : ""}${e.hora}</span>
      <span class="que"><b>${e.tipo}</b>${marca}${detalle?' <span class="det">'+detalle+'</span>':''}</span>
      <span class="monto">−${fmt(e.monto)}</span>
      <button class="quitar" title="Anular este egreso" aria-label="Anular este egreso">${icono("cruz")}</button>`;
    row.querySelector(".quitar").onclick=async()=>{
      if(!await preguntar({ titulo: `¿Anular el egreso de ${fmt(e.monto)}?`, texto: e.tipo || "", si: "Anular", peligro: true })) return;
      const r=await authFetch("/api/egresos/"+e.id,{method:"DELETE"});
      if(!r.ok){ toast("No se pudo"); return; }
      toast("Egreso anulado"); cargarEgresosHoy();
    };
    cont.appendChild(row);
  });
}

async function init(){
  const cfg=await (await authFetch("/api/config")).json();
  NEGOCIO=cfg.negocio||{};              // encabezado del papel impreso
  CATALOGO=await (await authFetch("/api/catalogo")).json();
  CLIENTES=await (await authFetch("/api/clientes")).json();
  await cargarEmpleados();
  await cargarListas(cfg);
  ponerLapices();
  pintarRail();
  renderCategorias(); restaurarBorrador(); pintarOtroDia(); renderTicket(); mostrarBotones();
  cargarSenas(false);
  cargarEgresosHoy(); avisoEgresoPrivado();
  const deLaFicha=sessionStorage.getItem("facturar_cliente");
  sessionStorage.removeItem("facturar_cliente");
  if(deLaFicha){
    $("#cliente").value=deLaFicha;
    // Con el id puesto se ven sus señas; si no, se le cobraría sin descontarlas.
    const esa = CLIENTES.find(c => c.nombre === deLaFicha);
    if(esa){ clienteIdSel = esa.id; cargarSenas(true); }
  }
}

/* Quién atendió sale de la lista de empleados y es obligatorio: de este nombre
   sale la comisión, y un ticket sin él es un trabajo que no se le paga a nadie.

   Con la lista vacía no frena el cobro: el local tiene que poder facturar igual
   y ese ticket se completa después desde el detalle. */
async function cargarEmpleados(){
  try{ EMPLEADOS = await (await authFetch("/api/empleados")).json(); }
  catch(e){ EMPLEADOS = []; }
  // Sin preselección a propósito: si viniera con una elegida, el día que atiende
  // la otra se cobra a nombre de quien no trabajó y la comisión se la lleva la
  // que no estaba. Un renglón más por cobro es más barato que eso.
  $("#peluquero").innerHTML = EMPLEADOS.length
    ? `<option value="">Elegí…</option>` + EMPLEADOS.map(e=>`<option>${e.nombre}</option>`).join("")
    : `<option value="">(no hay empleados cargados)</option>`;
}

/* ---------- Las listas configurables ----------
   Se cargan de una y se releen cuando alguien las toca desde el panel del
   lapicito. Se guarda y se repone lo que estaba elegido: cambiar la lista no
   tiene por qué cambiar el ticket que estás armando. */
async function cargarListas(cfg){
  if(!cfg) cfg = await (await authFetch("/api/config")).json();
  const eraPago   = $("#egPago").value;
  const eraDesc   = descNombre;

  $("#egPago").innerHTML=(cfg.formas_pago||[]).map(f=>`<option>${f}</option>`).join("");
  TIPOS_PRIVADOS = new Set((cfg.tipos_privados||[]).map(t=>t.toLowerCase()));
  // El backend ya los manda con los privados primero. Acá solo se los rotula:
  // en un datalist un tipo privado y uno común se ven exactamente igual, y
  // elegir el equivocado significa que el egreso lo ve quien no tiene que verlo.
  $("#egTipos").innerHTML=(cfg.tipos_egreso||[]).map(t=>
    TIPOS_PRIVADOS.has(t.toLowerCase())
      ? `<option value="${t}" label="${t} · privado">`
      : `<option value="${t}">`).join("");
  $("#aliasList").innerHTML=(cfg.alias||[]).map(a=>`<option value="${a}">`).join("");
  DESCUENTOS=await (await authFetch("/api/descuentos")).json();
  $("#descuento").innerHTML='<option value="">Sin descuento</option>'+
    DESCUENTOS.map((d,i)=>`<option value="${i}">${esc(d.nombre)} ${d.porcentaje}%</option>`).join("");
  AJUSTES=await (await authFetch("/api/ajustes-item")).json();   // descuentos/recargos por línea

  // reponer lo que estaba elegido, si sigue existiendo
  if(eraPago  && [...$("#egPago").options].some(o=>o.value===eraPago))       $("#egPago").value = eraPago;
  if(eraDesc){
    const i = DESCUENTOS.findIndex(d => d.nombre === eraDesc);
    if(i >= 0){ $("#descuento").value = String(i); descPct = DESCUENTOS[i].porcentaje; }
    else { descPct = 0; descNombre = null; }   // lo borraron mientras tanto
  }
}

/* El lapicito al lado de cada desplegable que sale de una lista: abre la lista
   ahí mismo, para no irse a Admin con el ticket a medio hacer.

   Se ponen desde acá y no en el HTML para no repetir seis veces la envoltura, y
   porque el campo tiene que quedar en un contenedor flexible junto al botón. */
function ponerLapiz(selCampo, cualLista){
  const campo = $(selCampo);
  if(!campo || campo.parentElement.classList.contains("con-lapiz")) return;
  const caja = document.createElement("span");
  caja.className = "con-lapiz";
  // El campo puede traer un flex del HTML; ahora ese flex es de la caja.
  caja.style.flex = campo.style.flex || "";
  campo.style.flex = "";
  campo.parentElement.insertBefore(caja, campo);
  caja.appendChild(campo);
  caja.appendChild(Listas.botonEditar(cualLista, async hubo => {
    if(!hubo) return;
    await cargarListas();
    renderTicket();              // el descuento puede haber cambiado el total
    avisoEgresoPrivado();        // y un tipo puede haber pasado a privado
  }));
}

function ponerLapices(){
  ponerLapiz("#descuento",     "descuentos");
  ponerLapiz("#aliasTransfer", "alias");
  ponerLapiz("#egTipo",        "tipos");
  ponerLapiz("#egPago",        "formas");
}

// El precio de lista lleva el peso; el de descuento va de apoyo, chiquito al lado.
function precioBtn(it){
  return `<span class="precios"><span class="p-tr">${fmt(it.precio_transfer)}</span>`+
         `<span class="p-ef">c/desc ${fmt(it.precio)}</span></span>`;
}
function categorias(){
  const set=[], vistos=new Set();
  CATALOGO.forEach(it=>{ if(!vistos.has(it.categoria)){vistos.add(it.categoria);set.push(it.categoria);} });
  return set.sort((a,b)=>a.localeCompare(b,'es'));
}

/* "A comisión" no es una categoría sino un atajo: junta los trabajos que se
   pagan a quien los hace, que están repartidos en cortes, color y reflejos, sin
   sacarlos de la suya. El nombre empieza con caracteres que ninguna categoría
   real puede tener, para que nunca choque con una escrita a mano. */
const CAT_COMISION = "\u0000comision";
function itemsDe(cat){
  return cat === CAT_COMISION ? CATALOGO.filter(i => i.es_comision)
                              : CATALOGO.filter(i => i.categoria === cat);
}
function rotuloCat(cat){ return cat === CAT_COMISION ? "A comisión" : cat; }

/* El rail se dibuja UNA vez y queda siempre a la vista: desde cualquier lugar
   (dentro de un grupo, o buscando) se puede saltar a otra categoría sin volver. */
function pintarRail(){
  const rail=$("#catPills"); rail.innerHTML="";
  const cuentas=new Map();
  CATALOGO.forEach(it=>cuentas.set(it.categoria,(cuentas.get(it.categoria)||0)+1));
  const agregar=(cat, etiqueta, cuenta, extra)=>{
    const b=document.createElement("button");
    b.className="cat-pill" + (extra || ""); b.dataset.cat=cat;
    b.innerHTML=`<span class="nom">${esc(etiqueta)}</span><span class="cuenta">${cuenta}</span>`;
    b.onclick=()=>{ $("#buscar").value=""; abrirCategoria(cat); };
    rail.appendChild(b);
  };
  // Primera de todas y marcada aparte: es un atajo, no una categoría más. Si no
  // hay ningún ítem a comisión no aparece, para no ofrecer una puerta vacía.
  const aComision = CATALOGO.filter(i=>i.es_comision).length;
  if(aComision) agregar(CAT_COMISION, "A comisión", aComision, " especial");
  categorias().forEach(c => agregar(c, c, cuentas.get(c) || 0));
}
function marcarRail(cat){
  $("#catPills").querySelectorAll(".cat-pill").forEach(p=>p.classList.toggle("on", p.dataset.cat===cat));
}

function renderCategorias(){
  // Sin categoría elegida abrimos la primera: en tablet es un toque menos y la
  // grilla nunca arranca vacía.
  const cats=categorias();
  if(cats.length){ abrirCategoria(cats[0]); return; }
  vista="cats"; catActual=null; grupoActual=null;
  $("#barraNav").style.display="none";
  $("#items").innerHTML='<p class="muted" style="grid-column:1/-1;">No hay ítems cargados.</p>';
}
function abrirCategoria(cat){
  vista="items"; catActual=cat; grupoActual=null;
  marcarRail(cat);
  $("#barraNav").style.display="none";
  const items=itemsDe(cat);
  const grupos=new Map();
  items.forEach(it=>{ const{base,variante}=parseNombre(it.nombre);
    if(!grupos.has(base))grupos.set(base,[]); grupos.get(base).push({variante,it}); });
  const g=$("#items"); g.innerHTML="";
  [...grupos.entries()].forEach(([base,arr])=>{
    if(arr.length===1){
      const it=arr[0].it; const b=document.createElement("button"); b.className="btn-item";
      // En "A comisión" los ítems vienen de categorías distintas, así que cada uno
      // dice de cuál es. Adentro de una categoría el dato sobra: son todos de ahí.
      const mini = cat === CAT_COMISION ? `<span class="cat-mini">${esc(it.categoria)}</span>` : "";
      b.innerHTML=`<span class="n">${it.nombre}</span>${mini}${precioBtn(it)}`;
      b.onclick=()=>agregar(it); g.appendChild(b);
    } else {
      const labels=arr.map(a=>a.variante).filter(Boolean).sort((a,b)=>ordenVar(a)-ordenVar(b));
      const b=document.createElement("button"); b.className="btn-item grupo";
      b.innerHTML=`<span class="n">${base}&nbsp;›<span class="hint">${labels.join(" · ")||"opciones"}</span></span>${precioBtn(arr[0].it)}`;
      b.onclick=()=>abrirGrupo(base,arr); g.appendChild(b);
    }
  });
}
function abrirGrupo(base,arr){
  vista="grupo"; grupoActual=base;
  $("#barraNav").style.display="flex";
  $("#volver").textContent="← "+rotuloCat(catActual); $("#tituloCat").textContent=base;
  const ordenado=[...arr].sort((a,b)=>ordenVar(a.variante)-ordenVar(b.variante));
  const g=$("#items"); g.innerHTML="";
  ordenado.forEach(({variante,it})=>{
    const b=document.createElement("button"); b.className="btn-item";
    b.innerHTML=`<span class="n">${variante||it.nombre}</span>${precioBtn(it)}`;
    b.onclick=()=>agregar(it); g.appendChild(b);
  });
}
function buscar(q){
  vista="buscar";
  marcarRail(null);                        // buscando no hay categoría activa
  $("#barraNav").style.display="flex";
  $("#volver").textContent="← Volver"; $("#tituloCat").textContent=`"${q}"`;
  const n=sinAcentos(q);
  const res=CATALOGO.filter(i=>sinAcentos(i.nombre).includes(n) || sinAcentos(i.categoria).includes(n));
  const g=$("#items"); g.innerHTML="";
  if(res.length===0){ g.innerHTML='<p class="muted">Nada coincide.</p>'; return; }
  res.forEach(it=>{
    const b=document.createElement("button"); b.className="btn-item";
    // al buscar sí conviene ver de qué categoría es cada resultado
    b.innerHTML=`<span class="n">${esc(it.nombre)}</span>`+
                `<span class="cat-mini">${esc(it.categoria)}</span>${precioBtn(it)}`;
    b.onclick=()=>agregar(it); g.appendChild(b);
  });
}

$("#buscar").oninput=e=>{ const q=e.target.value.trim(); if(q.length===0){renderCategorias();return;} buscar(q); };
$("#volver").onclick=()=>{
  $("#buscar").value="";
  // desde un grupo se vuelve a su categoría; desde la búsqueda, a la última abierta
  abrirCategoria(catActual || categorias()[0]);
};

function agregar(it){
  // Solo se acumula con una línea SIN ajuste: si la de arriba tiene un descuento
  // propio, sumarle una unidad se lo aplicaría también, que no es lo que se quiere.
  const ex=ticket.find(l=>l.item_id===it.id && !l.precioEditado && !l.ajustePct);
  if(ex){ ex.cantidad++; } else {
    ticket.push({item_id:it.id, nombre:it.nombre, precio:it.precio, precioTransfer:it.precio_transfer,
                 precioCatalogo:it.precio, cantidad:1, precioEditado:false,
                 ajustePct:0, ajusteMonto:0, ajusteNombre:null});
  }
  renderTicket();
}

// --- Ajuste por línea ---------------------------------------------------
// POR UNIDAD, con signo y excluyentes: porcentaje O monto fijo. Mismo criterio
// que precio_con_ajuste() en el backend: si hay monto manda el monto, el mismo
// importe se resta de las dos listas y nunca baja de 0.
const conAjuste = (base, pct, monto) => {
  base = base || 0;
  if(monto) return Math.max(base + monto, 0);
  return pct ? EscPos.redondear(base * (100 + pct) / 100) : base;
};
const precioAjEf = l => conAjuste(l.precio,         l.ajustePct, l.ajusteMonto);
const precioAjTr = l => conAjuste(l.precioTransfer, l.ajustePct, l.ajusteMonto);
// Un ajuste "existe" si tiene porcentaje o monto. Se pregunta en varios lados,
// así que va una sola vez acá.
const hayAj = l => !!(l.ajustePct || l.ajusteMonto);
// El ajuste que se comió el ítem: el backend lo deja en $0 sin quejarse, así
// que lo dice la pantalla. Se mira el efectivo, que es la lista más baja.
const seLoComeElAjuste = l => hayAj(l) && (l.precio || 0) > 0 && precioAjEf(l) === 0;
let AJUSTES = [];                 // lista configurada en admin

/* --- Extras del comprobante ---
   Cargos sueltos que se suman al final, después de todos los descuentos, y que
   siempre salen impresos. No son ítems del catálogo ni llevan cantidad. */
let EXTRAS = [];                  // [{concepto, monto}]
/* La del comprobante en curso: vive hasta limpiar() y en el borrador, así un
   reintento —aunque sea después de recargar— le pide al backend el mismo. */
let CLAVE = null;
const SIN_CONEXION = "Sin conexión: volvé a tocar, no se cobra dos veces";

function renderExtras(){
  const cont=$("#listaExtras"); cont.innerHTML="";
  EXTRAS.forEach((e,i)=>{
    const row=document.createElement("div"); row.className="extra-linea";
    row.innerHTML=`<span class="cn">${esc(e.concepto)}</span>
                   <span class="mt">${fmt(e.monto)}</span>
                   <button class="quitar" title="Quitar" aria-label="Quitar">${icono("cruz")}</button>`;
    row.querySelector(".quitar").onclick=()=>{ EXTRAS.splice(i,1); renderExtras(); actualizarTotales(); };
    cont.appendChild(row);
  });
}

// Cargada acá, una seña SUMA al ticket: es un cobro de peluquería con otro nombre.
const esSena = t => /\bsenas?\b/.test(sinAcentos(t));
const NO_ES_SENA = "La seña no es un ítem: se toma con \"+ Seña\", al lado del cliente";

function agregarExtra(){
  const concepto=$("#exConcepto").value.trim();
  const monto=parseInt($("#exMonto").value)||0;
  if(!concepto){ toast("Poné un concepto"); return; }
  if(monto<=0){ toast("El monto tiene que ser mayor a 0"); return; }
  if(esSena(concepto)){ toast(NO_ES_SENA); return; }
  if(monto > TOPE_PRECIO){ toast(PRECIO_IRREAL); return; }
  EXTRAS.push({concepto, monto});
  $("#exConcepto").value=""; $("#exMonto").value="";
  renderExtras(); actualizarTotales(); guardarBorrador();
  $("#exConcepto").focus();
}

/* Cómo se lee un ajuste de la lista de admin en el desplegable. */
const etiquetaAj = a => a.monto
  ? `${a.monto<0?"−":"+"}${fmt(Math.abs(a.monto))} c/u`
  : `${a.porcentaje<0?"−":"+"}${Math.abs(a.porcentaje)}%`;

/* Si la línea tiene puesto exactamente este ajuste de la lista. */
const coincideAj = (l, a) => l.ajusteNombre === a.nombre
  && (l.ajusteMonto||0) === (a.monto||0)
  && (l.ajustePct||0)   === (a.monto ? 0 : a.porcentaje);

/* El botón del ajuste muestra lo que está aplicado: "−10%", "−$2.000" o, si no
   hay nada, el símbolo del tipo que se usó la última vez. */
function claseAj(l){
  const v = l.ajusteMonto || l.ajustePct || 0;
  return v < 0 ? "aj desc" : v > 0 ? "aj rec" : "aj";
}
function textoAj(l){
  if(l.ajusteMonto) return `${l.ajusteMonto<0?"−":"+"}${fmt(Math.abs(l.ajusteMonto))}`;
  if(l.ajustePct)   return `${l.ajustePct<0?"−":"+"}${Math.abs(l.ajustePct)}%`;
  return "%";
}

/* El renglón de abajo de la línea, y en rojo si el ajuste la dejó en $0. */
function pintarNotaAj(nota, l){
  nota.textContent = hayAj(l) ? "↳ " + detalleAj(l) + (seLoComeElAjuste(l) ? " · queda en $0" : "") : "";
  nota.classList.toggle("come", seLoComeElAjuste(l));
}

/* Cómo se describe el ajuste en palabras, para el renglón de abajo de la línea. */
function detalleAj(l){
  const neg = (l.ajusteMonto || l.ajustePct) < 0;
  const cuanto = l.ajusteMonto
    ? `${neg?"−":"+"}${fmt(Math.abs(l.ajusteMonto))} c/u`
    : `${neg?"−":"+"}${Math.abs(l.ajustePct)}%`;
  return `${l.ajusteNombre || (neg ? "Descuento" : "Recargo")} ${cuanto}`;
}

/* Precios de una línea listos para pintar. Está aparte del render completo porque
   mientras se tipea un porcentaje hay que refrescarlos sin volver a dibujar la
   línea entera (si no, el input pierde el foco a mitad de lo que estás cargando). */
function htmlPrecios(l, dosColumnas){
  const aj = hayAj(l);
  const tachado = base => aj ? `<span class="precio-viejo">${fmt(base)}</span> ` : "";
  return dosColumnas
    ? `<span style="display:flex;gap:12px;font-size:13px;min-width:130px;text-align:right;">
         <span><span style="font-size:var(--fs-xs);color:var(--text-tenue);">Lista</span><br>${tachado(l.precioTransfer)}${fmt(precioAjTr(l))}</span>
         <span><span style="font-size:var(--fs-xs);color:var(--text-tenue);">Con desc.</span><br>${tachado(l.precio)}${fmt(precioAjEf(l))}</span>
       </span>`
    : `<span style="min-width:110px;text-align:right;">${tachado(l.precioTransfer)}${fmt(precioAjTr(l))} <span style="color:var(--text-tenue);font-size:var(--fs-xs);">(c/desc ${fmt(precioAjEf(l))} )</span></span>`;
}

$("#item-extra").onclick=()=>agregarItem();

$("#btnAddExtra").onclick=()=>agregarExtra();
// Enter en cualquiera de los dos campos también lo suma
["#exConcepto","#exMonto"].forEach(sel=>{
  $(sel).onkeydown = e => { if(e.key==="Enter"){ e.preventDefault(); agregarExtra(); } };
});

function agregarItem(){
  // 'editando:true' marca la línea como "en edición": mientras esté así se muestran
  // los inputs y no se puede cobrar. Recién al tocar 💾 pasa a false y queda fija.
  ticket.push({item_id: null, nombre: "", precio: 0, precioTransfer: 0,
              precioCatalogo: 0, cantidad: 1, precioEditado:false, editando:true,
              ajustePct:0, ajusteMonto:0, ajusteNombre:null});
  renderTicket();
}

// Precio transferencia = efectivo x 1,1111 redondeado hacia arriba a múltiplo de 100.
// (Mismo criterio que el backend en config_extra.calcular_transfer.)
const calcularTransfer = precioEfvo => Math.ceil((precioEfvo||0) * 1.1111 / 100) * 100;
// El mismo TOPE_PRECIO del backend: más que eso es una tecla que se quedó apretada.
const TOPE_PRECIO = 10000000;
const PRECIO_IRREAL = "Ese precio no parece real: es más de $10.000.000";

// Confirma un ítem extra: valida, lo deja fijo y sale del modo edición.
function guardarItemExtra(l){
  l.nombre = (l.nombre || "").trim();
  if(l.nombre === "" || !(l.precio > 0)){ toast("Completá nombre y precio del ítem"); return; }
  if(esSena(l.nombre)){ toast(NO_ES_SENA); return; }
  if(l.precio > TOPE_PRECIO){ toast(PRECIO_IRREAL); return; }
  l.precioEditado = true;
  l.editando = false;
  renderTicket();
}

function renderTicket(){
  const esEf = formaPago==="efectivo";
  const esPresu = document.getElementById("btnPresu").classList.contains("on");
  const cont=$("#lineas"); cont.innerHTML="";

  if(ticket.length===0){ cont.innerHTML='<p class="muted">Tocá un servicio para empezar.</p>'; }
  marcarAtendio();
  ticket.forEach((l,i)=>{

    const editando = !!l.editando;          // línea de ítem extra abierta para editar
    const esExtra  = l.item_id === null;     // ítem cargado a mano (ya guardado o en edición)
    const row=document.createElement("div"); row.className = "linea" + (editando ? " editando" : "");

    const aj = hayAj(l);
    const preciosHTML = `<span class="precios-linea">${htmlPrecios(l, esPresu && !editando)}</span>`;
    const ajClase = claseAj(l), ajTexto = textoAj(l);
    const ajTitulo = aj ? esc(l.ajusteNombre || "Ajuste manual") : "Descuento o recargo de este ítem";
    const enPesos = !!l.ajusteMonto || l.ajusteUnidad === "$";

    row.innerHTML=`
      ${editando
        ?`<input class="nombre-item-extra" maxlength="60" placeholder="Nombre del ítem" value="${esc(l.nombre)}">
          <div class="precio-extra-box"><span class="pfx">$</span><input class="precio-item-extra" inputmode="numeric" maxlength="9" placeholder="Precio efvo." value="${l.precio>0?l.precio:''}"></div>
          <span class="transfer-vivo">transf ${fmt(l.precioTransfer)}</span>
          <button class="check-item-extra" title="Listo" aria-label="Listo">${icono("guardar")}</button>`
        : esExtra
        ?`<span class="n">${esc(l.nombre)}<button class="edit-item-extra" title="Editar ítem" aria-label="Editar ítem">${icono("lapiz")}</button></span>
          ${preciosHTML}`
        :`<span class="n">${l.nombre}</span>
          ${preciosHTML}`
      }
      ${editando ? "" : `<span class="aj-nota"></span>`}
      <div class="controles">
        ${editando ? "" : `<button class="${ajClase}" title="${ajTitulo}">${ajTexto}</button>`}
        <div class="qty separa"><button class="menos">−</button><span>${l.cantidad}</span><button class="mas">+</button></div>
        <button class="quitar" aria-label="Quitar">${icono("cruz")}</button>
      </div>
      ${l.ajusteAbierto && !editando ? `
      <div class="aj-panel">
        <span class="lbl">Ajuste:</span>
        <select class="aj-sel">
          <option value="">Sin ajuste</option>
          ${AJUSTES.map(a=>`<option value="${a.id}"${coincideAj(l,a)?" selected":""}>${esc(a.nombre)} (${etiquetaAj(a)})</option>`).join("")}
          <!-- "Otro…" queda elegido para cualquier ajuste que no sea igualito a
               uno de la lista: el tipeado a mano, y también el que salió de un
               ajuste que después se editó o se borró. Antes solo se fijaba en si
               tenía nombre, así que una línea con "Pelo largo −10%" a la que le
               cambiaban el porcentaje en la lista quedaba con el desplegable en
               "Sin ajuste" mientras el renglón seguía descontando. -->
          <option value="libre"${aj && !AJUSTES.some(a=>coincideAj(l,a))?" selected":""}>Otro…</option>
        </select>
        <button class="editar-lista aj-editar" type="button"
                title="Editar la lista de ajustes por ítem" aria-label="Editar la lista de ajustes por ítem">${icono("lapiz")}</button>
        <div class="aj-unidad">
          <button class="u-pct${enPesos?"":" on"}" type="button" title="Ajuste en porcentaje">Porc. %</button>
          <button class="u-mon${enPesos?" on":""}" type="button" title="Ajuste en pesos">Pesos</button>
        </div>
        <div class="pct-box">
          ${enPesos ? '<span class="pfx">$</span>' : ""}
          <input class="aj-valor" type="number" inputmode="numeric"
                 ${enPesos?"":'min="-100" max="100"'} placeholder="0"
                 value="${(enPesos ? l.ajusteMonto : l.ajustePct) || ''}">
          ${enPesos ? "" : '<span class="sfx">%</span>'}
        </div>
        <span class="lbl">(negativo descuenta)</span>
        <button class="quitar-aj">Listo</button>
      </div>` : ""}
    `;

    const nota = row.querySelector(".aj-nota");
    if(nota) pintarNotaAj(nota, l);

    // Ítem extra en edición: inputs de nombre/precio + guardar
    if(editando){
      const inputnombre = row.querySelector(".nombre-item-extra");
      inputnombre.oninput = e => { l.nombre = e.target.value; };

      const inputprecio = row.querySelector(".precio-item-extra");
      inputprecio.oninput = e => {
        l.precio = Number(e.target.value) || 0;
        l.precioTransfer = calcularTransfer(l.precio);
        row.querySelector(".transfer-vivo").textContent = "transf " + fmt(l.precioTransfer);
      };
      // Enter en cualquiera de los campos también guarda
      [inputnombre, inputprecio].forEach(inp => inp.onkeydown = e => { if(e.key === "Enter"){ e.preventDefault(); guardarItemExtra(l); } });
      // Salir de la fila con los dos campos puestos la cierra sola. Mientras
      // queda abierta el cobro está deshabilitado y nada lo dice, así que el 💾
      // era un peaje: ahora es un atajo.
      [inputnombre, inputprecio].forEach(inp => inp.onblur = () => setTimeout(() => {
        if(row.contains(document.activeElement)) return;
        if(l.editando && (l.nombre || "").trim() !== "" && l.precio > 0) guardarItemExtra(l);
      }, 0));
      row.querySelector(".check-item-extra").onclick = () => guardarItemExtra(l);
    } else if(esExtra){
      row.querySelector(".edit-item-extra").onclick = () => { l.editando = true; renderTicket(); };
    }

    // Ajuste de la línea: abrir/cerrar el panel, elegir de la lista o tipear a mano
    if(!editando){
      row.querySelector(".aj").onclick = () => { l.ajusteAbierto = !l.ajusteAbierto; renderTicket(); };
    }
    if(l.ajusteAbierto && !editando){
      const sel = row.querySelector(".aj-sel");
      const inp = row.querySelector(".aj-valor");
      sel.onchange = () => {
        if(sel.value === ""){ l.ajustePct = 0; l.ajusteMonto = 0; l.ajusteNombre = null; }
        else if(sel.value === "libre"){ l.ajusteNombre = null; }   // deja lo tipeado
        else {
          const a = AJUSTES.find(x => String(x.id) === sel.value);
          if(a){
            // El ajuste guardado trae su propia unidad: si es en pesos, el panel
            // se pasa a pesos solo.
            l.ajusteMonto = a.monto || 0;
            l.ajustePct   = a.monto ? 0 : a.porcentaje;
            l.ajusteUnidad = a.monto ? "$" : "%";
            l.ajusteNombre = a.nombre;
          }
        }
        renderTicket();
      };
      // Cambiar de % a $ (o al revés) arranca de cero: convertir "−10%" a un
      // monto daría un número distinto por cada línea y sería peor que empezar
      // de nuevo. Se recuerda la unidad elegida para la próxima vez.
      const cambiarUnidad = u => {
        l.ajusteUnidad = u; l.ajustePct = 0; l.ajusteMonto = 0; l.ajusteNombre = null;
        renderTicket();
        // el input del panel recién dibujado queda listo para tipear
        const nuevo = document.querySelectorAll(".linea")[i]?.querySelector(".aj-valor");
        if(nuevo) nuevo.focus();
      };
      row.querySelector(".u-pct").onclick = () => cambiarUnidad("%");
      row.querySelector(".u-mon").onclick = () => cambiarUnidad("$");

      /* Editar la lista de ajustes desde el propio renglón, para el que vas a
         volver a usar; el suelto se tipea con "Otro…". Lo que la línea ya tiene
         no se toca: su nombre quedó copiado ahí. */
      row.querySelector(".aj-editar").onclick = () => Listas.abrir("ajustes", async hubo => {
        if(!hubo) return;
        await cargarListas();
        renderTicket();
      });

      inp.oninput = () => {
        let v = parseInt(inp.value);
        if(isNaN(v)) v = 0;
        if(enPesos){
          l.ajusteMonto = v; l.ajustePct = 0;
        } else {
          l.ajustePct = Math.max(-100, Math.min(100, v)); l.ajusteMonto = 0;
        }
        l.ajusteNombre = null;          // si lo tipea a mano, ya no es uno de la lista
        // Refrescamos a mano lo que cambia, en vez de redibujar: así el input
        // conserva el foco y el cursor mientras se sigue escribiendo.
        sel.value = v ? "libre" : "";
        const btn = row.querySelector(".aj");
        btn.className = claseAj(l); btn.textContent = textoAj(l);
        if(nota) pintarNotaAj(nota, l);
        row.querySelector(".precios-linea").innerHTML = htmlPrecios(l, esPresu && !editando);
        actualizarTotales();
      };
      row.querySelector(".quitar-aj").onclick = () => { l.ajusteAbierto = false; renderTicket(); };
    }

    // onclicks
    row.querySelector(".mas").onclick=()=>{ l.cantidad++; renderTicket(); };
    row.querySelector(".menos").onclick=()=>{ l.cantidad--; if(l.cantidad<=0) ticket.splice(i,1); renderTicket(); };
    row.querySelector(".quitar").onclick=()=>{ ticket.splice(i,1); renderTicket(); };

    cont.appendChild(row);
  });

  actualizarTotales();
}

/* Los totales van aparte del render de las líneas: así, mientras se tipea un
   porcentaje a mano, se pueden recalcular sin volver a dibujar el input
   (redibujarlo le sacaría el foco en la mitad de lo que estás escribiendo). */
function actualizarTotales(){
  const esEf = formaPago==="efectivo";
  const esPresu = document.getElementById("btnPresu").classList.contains("on");

  // --- subtotales base (ya con el ajuste de cada línea aplicado) ---
  const totalEf = ticket.reduce((a,l)=>a+precioAjEf(l)*l.cantidad,0);     // a precio efectivo
  const totalTr = ticket.reduce((a,l)=>a+precioAjTr(l)*l.cantidad,0);     // a precio transfer
  const subTr = totalTr;           // subtotal transfer (el que se ve siempre)
  const subEf = totalEf;           // subtotal efectivo

  // descuento de catálogo (jubilado, promo, etc.)
  const hayDescCat = descPct > 0;
  const descCatTr = hayDescCat ? EscPos.redondear(subTr * descPct / 100) : 0;
  const descCatEf = hayDescCat ? EscPos.redondear(subEf * descPct / 100) : 0;
  const descCat = hayDescCat ? (esEf ? descCatEf : descCatTr) : 0;

  // En presupuesto, mostrar AMBOS subtotales (Lista/Descuento); en ticket, solo el de la forma seleccionada
  // Presupuesto: dos columnas de importes. El encabezado dice cuál es cuál, así
  // que cada renglón solo pone los números.
  $("#totales").classList.toggle("presu", esPresu);
  pintarAvisoBorrador();
  $("#subtotal").textContent  = fmt(subTr);
  $("#subtotal2").textContent = esPresu ? fmt(subEf) : "";

  // Extras: entran al final, sin que ningún descuento los toque
  const extrasTotal = EXTRAS.reduce((a,e)=>a+(e.monto||0),0);
  totalEfLista = subEf - descCatEf + extrasTotal;
  totalTrLista = subTr - descCatTr + extrasTotal;

  // La seña va después del subtotal y antes del 10% de efectivo, como en el papel.
  // Lo que tapa en cada lista lo calculó el backend, que es el que la aplica.
  const conSena = !esPresu && SENAS.length > 0 && ticket.length > 0;
  const tapaT = conSena ? Math.min(totalTrLista, SENAS.reduce((a,s)=>a+valorSena(s),0)) : 0;
  const tapaE = conSena ? Math.min(totalEfLista, SENAS.reduce((a,s)=>a+valorSenaEfectivo(s),0)) : 0;
  $("#rowSena").style.display = conSena ? "" : "none";
  $("#rowSubSena").style.display = conSena ? "" : "none";
  $("#senaMonto").textContent = "−"+fmt(tapaT);
  $("#subSenaMonto").textContent = fmt(subTr - tapaT);

  // descuento efectivo = diferencia de las 2 listas, con la seña ya restada en cada una
  const descEfvo = (subTr - tapaT) - (subEf - tapaE);
  const pctEfvo = subTr - tapaT > 0 ? (descEfvo/(subTr - tapaT)*100) : 0;
  // En presupuesto, mostrar siempre; en ticket, solo si es efectivo
  $("#rowDescEfvo").style.display = ((esPresu || esEf) && ticket.length>0 && !(conSena && descEfvo === 0)) ? "" : "none";
  $("#descEfvoLabel").textContent = esPresu ? `Diferencia` : `Descuento (${pctEfvo.toFixed(2)}%)`;
  $("#descEfvoMonto").textContent = "−"+fmt(descEfvo);

  // subtotal con descuento de catálogo
  const hayDescCatYPresu = hayDescCat && esPresu;
  const hayDescCatYEf = hayDescCat && esEf;
  $("#rowSubEfvo").style.display = (hayDescCatYPresu || hayDescCatYEf) ? "" : "none";
  if(hayDescCatYPresu){
    document.querySelector("#rowSubEfvo .lbl").textContent = "Subtotal c/desc";
    $("#subEfvoMonto").textContent  = fmt(subTr - descCatTr);
    $("#subEfvoMonto2").textContent = fmt(subEf - descCatEf);
  } else {
    $("#subEfvoMonto").textContent = fmt(subEf - tapaE);
    $("#subEfvoMonto2").textContent = "";
  }

  $("#rowDescCat").style.display = (hayDescCat && ticket.length>0) ? "" : "none";
  $("#descCatLabel").textContent = descNombre || "Descuento";
  if(esPresu && hayDescCat){
    $("#descCatMonto").textContent  = "−"+fmt(descCatTr);
    $("#descCatMonto2").textContent = "−"+fmt(descCatEf);
  } else {
    $("#descCatMonto").textContent  = "−"+fmt(descCat);
    $("#descCatMonto2").textContent = "";
  }

  $("#rowExtras").style.display = extrasTotal>0 ? "" : "none";
  $("#extrasMonto").textContent  = "+"+fmt(extrasTotal);
  $("#extrasMonto2").textContent = "+"+fmt(extrasTotal);

  // total
  totalEfActual = totalEfLista - tapaE;
  totalTrActual = totalTrLista - tapaT;
  const total = esEf ? totalEfActual : totalTrActual;
  $("#cpEfectivo").textContent = fmt(totalEfActual);
  $("#cpTransfer").textContent = fmt(totalTrActual);
  if(esPresu){
    $("#total").textContent  = fmt(subTr - descCatTr + extrasTotal);
    $("#total2").textContent = fmt(subEf - descCatEf + extrasTotal);
    totalActual = subEf - descCatEf + extrasTotal;  // usar total efectivo para operaciones
  } else {
    $("#total").textContent = fmt(total);
    $("#total2").textContent = "";
    totalActual = total;
  }

  actualizarAcciones();
  guardarBorrador();
  
}

// ---- Borrador del ticket: sobrevive al cambiar de pantalla ----
const BORRADOR_KEY = "ticketBorrador";

function guardarBorrador(){
  localStorage.setItem(BORRADOR_KEY, JSON.stringify({
    guardado: Date.now(),
    ticket,
    cliente: $("#cliente").value,
    clienteIdSel,
    notaCliente: $("#notaCliente").textContent,
    peluquero: $("#peluquero").value,
    descPct, descNombre,
    fechaServicio: hayOtroDia() ? $("#fechaServicio").value : "",
    descuentoSel: $("#descuento").value,   // el índice elegido en el select de descuento
    formaPago, formaAbono,
    deja: $("#dejaMonto").value,
    alias: $("#aliasTransfer").value,
    extras: EXTRAS,
    clave: CLAVE
  }));
}

function restaurarBorrador(){
  const raw = localStorage.getItem(BORRADOR_KEY);
  if(!raw) return;
  try{
    const d = JSON.parse(raw);
    // el plazo lo define auth.js, así que el menú y esta pantalla no pueden
    // quedar con dos ideas distintas de cuándo un borrador dejó de servir
    if(Date.now() - (d.guardado||0) > BORRADOR_HORAS*3600*1000){ localStorage.removeItem(BORRADOR_KEY); return; }
    if(!d.ticket || d.ticket.length === 0) return;   // nada útil que restaurar
    // Un ítem extra sin precio confirmado se restaura en modo edición (no como línea fija en $0).
    ticket = d.ticket.map(l => {
      if(l.item_id === null && !(l.precioEditado && l.precio > 0)) l.editando = true;
      return l;
    });
    $("#cliente").value = d.cliente || "";
    clienteIdSel = d.clienteIdSel ?? null;
    mostrarNotaCliente(d.notaCliente || "");
    $("#peluquero").value = d.peluquero || "";
    descPct = d.descPct || 0;
    descNombre = d.descNombre || null;
    if(hayOtroDia()) $("#fechaServicio").value = d.fechaServicio || "";
    $("#descuento").value = d.descuentoSel || "";
    EXTRAS = Array.isArray(d.extras) ? d.extras : [];
    renderExtras();
    if(EXTRAS.length) $("#extrasBox").open = true;   // si hay extras cargados, que se vean
    formaPago = d.formaPago || "";
    formaAbono = d.formaAbono || "efectivo";
    $("#dejaMonto").value = d.deja || "";
    $("#aliasTransfer").value = d.alias || "";
    pintarFormas();
    CLAVE = d.clave || null;
  }catch(e){ localStorage.removeItem(BORRADOR_KEY); }
}

function disableBotones(v){
  ["cobrar","crearPresu"].forEach(id=>{
    const b = $("#"+id); if(b) b.disabled = v;
  });
}

function mostrarBotones(){
  const esT = tipo==="ticket";
  $("#botsTicket").style.display = esT ? "block" : "none";
  $("#crearPresu").style.display = esT ? "none" : "block";

  // Al presupuesto la forma no le cambia nada: muestra e imprime las dos listas
  $("#comoPaga").hidden = !esT || !ticket.length;
  if(!esT && formaPago){ formaPago = ""; pintarFormas(); }
  renderTicket();   // repinta con la forma correcta
}

function actualizarAcciones(){
  const listo    = ticketListo();
  if(tipo === "presupuesto"){
    $("#crearPresu").disabled = !listo;   // el presupuesto solo necesita ítems + cliente
    return;
  }
  $("#comoPaga").hidden = !ticket.length;
  const b = $("#cobrar");
  b.disabled = !listo || !formaPago || $("#panelMixto").style.display === "block";
  b.textContent = textoCobrar();
  // En la barra del celular el total ya está al lado: va sin el monto
  b.dataset.corto = { efectivo: "Cobrar en efectivo", transfer: "Cobrar por transf.", mixto: "Cobrar mixto",
                      cuenta: montoDeja() > 0 ? "Cobrar y dejar a cuenta" : "Dejar a cuenta" }[formaPago] || "";
}

/* El botón dice lo que va a pasar: cuánto y cómo. Es la confirmación del cobro
   normal, que por eso no tiene cartel. */
function textoCobrar(){
  const deja = montoDeja();
  if(!ticket.length) return "Cobrar";
  if(SENAS.length && (formaPago === "efectivo" || formaPago === "transfer")
     && (formaPago === "efectivo" ? totalEfActual : totalTrActual) === 0) return "Cobrar con la seña";
  switch(formaPago){
    case "efectivo": return `Cobrar ${fmt(totalEfActual)} en efectivo`;
    case "transfer": return `Cobrar ${fmt(totalTrActual)} por transferencia`;
    case "mixto":    return "Cobrar mixto";
    case "cuenta":   return deja > 0 ? `Cobrar ${fmt(deja)} y dejar el resto a cuenta` : "Dejar todo a cuenta";
    default:         return "Elegí cómo paga";
  }
}
const montoDeja = () => formaPago === "cuenta" ? Math.max(0, parseInt($("#dejaMonto").value) || 0) : 0;

function pintarFormas(){
  document.querySelectorAll("#comoPaga .cp").forEach(b => b.classList.toggle("on", b.dataset.forma === formaPago));
  document.querySelectorAll("#dejaBox [data-abono]").forEach(b => b.classList.toggle("on", b.dataset.abono === formaAbono));
  $("#dejaBox").hidden = formaPago !== "cuenta";
  // El alias va con la plata que entra por transferencia, sea el total o lo que deja
  $("#aliasBox").hidden = !(formaPago === "transfer" || (formaPago === "cuenta" && formaAbono === "transfer" && montoDeja() > 0));
}

// El ticket está "listo" para cobrar si tiene al menos un ítem, un cliente cargado
// y ningún ítem extra a medio cargar (sin confirmar con 💾).
function ticketListo(){
  return ticket.length > 0 && $("#cliente").value.trim() !== "" && !ticket.some(l=>l.editando);
}

$("#cliente").oninput = actualizarAcciones;
$("#btnTicket").onclick=()=>{ tipo="ticket"; $("#btnTicket").classList.add("on"); $("#btnPresu").classList.remove("on"); mostrarBotones(); };
$("#btnPresu").onclick=()=>{ tipo="presupuesto"; $("#btnPresu").classList.add("on"); $("#btnTicket").classList.remove("on"); mostrarBotones(); };
$("#comoPaga").onclick = e => {
  const f = e.target.closest("[data-forma]"), a = e.target.closest("[data-abono]");
  if(f){
    formaPago = f.dataset.forma;
    if(formaPago !== "mixto") $("#panelMixto").style.display = "none";
    if(formaPago === "cuenta") $("#dejaMonto").focus();
  } else if(a) formaAbono = a.dataset.abono;
  else return;
  pintarFormas(); renderTicket();
};
$("#dejaMonto").oninput = () => { pintarFormas(); actualizarAcciones(); guardarBorrador(); };
$("#aliasTransfer").oninput = guardarBorrador;

$("#descuento").onchange=e=>{
  const v=e.target.value;
  if(v===""){ descPct=0; descNombre=null; }
  else { const d=DESCUENTOS[parseInt(v)]; descPct=d.porcentaje; descNombre=d.nombre; }
  renderTicket();
};


/* ---- Servicio de otro día ----
   Se anota con la fecha en que se hizo, así la venta y la plata caen en la caja
   de ESE día; el comprobante guarda además cuándo se lo cargó, y de ahí sale el
   "anotado el 30/8" del papel. Uno de otro día NO se imprime: el cliente se fue. */
function fechaHoyLocal(){
  // el input date quiere AAAA-MM-DD en hora local, no el ISO en UTC
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;
}

/* Para el empleado el bloque entero no está en la pantalla (ajustarPorRol lo
   borró), así que todo lo de acá abajo tiene que aguantar que el campo no
   exista. Sin fecha elegida el comprobante sale con la de hoy, que es
   exactamente lo que tiene que pasar. */
const hayOtroDia = () => !!$("#fechaServicio");

// La fecha elegida, o null si es hoy (que es lo mismo que no mandar nada).
function fechaElegida(){
  if(!hayOtroDia()) return null;
  const v = $("#fechaServicio").value;
  return (v && v !== fechaHoyLocal()) ? v : null;
}
const esDeOtroDia = () => fechaElegida() !== null;

function pintarOtroDia(){
  if(!hayOtroDia()){ actualizarAcciones(); return; }
  const f = fechaElegida();
  $("#otroDiaBox").classList.toggle("activo", !!f);
  const nota = $("#notaOtroDia");
  nota.style.display = f ? "" : "none";
  if(f){
    const [a,m,d] = f.split("-");
    nota.textContent = `Se va a anotar como servicio del ${Number(d)}/${Number(m)}/${a}. `
                     + `Entra en la caja de ese día y no se imprime.`;
    $("#otroDiaBox").open = true;   // si quedó una fecha vieja, que se vea
  }
  actualizarAcciones();
}

if(hayOtroDia()){
  $("#fechaServicio").onchange = () => { pintarOtroDia(); guardarBorrador(); };
  $("#btnHoy").onclick = () => { $("#fechaServicio").value = fechaHoyLocal(); pintarOtroDia(); guardarBorrador(); };
}

/* ---- Impresión ----
   Sale sola al terminar de cobrar, con el MISMO generador que la pantalla de
   impresión. Se llama SIEMPRE después de limpiar: el esquema rawbt: es una
   navegación y sin RawBT instalado se va de la página. */
async function imprimirComprobante(id){
  try{
    const r = await authFetch("/api/comprobantes/"+id);
    if(!r.ok) throw new Error("no se pudo leer el comprobante");
    const comp = await r.json();
    location.href = EscPos.urlRawbt(EscPos.deComprobante(comp, NEGOCIO));
  }catch(e){
    // Que falle la impresión no puede tapar que el cobro sí salió: se avisa y
    // queda el botón de arriba para mandarlo a mano.
    toast("Cobrado, pero no se pudo imprimir — usá el botón de imprimir");
  }
}

/* El cobro normal no pregunta nada: el botón ya dice cuánto y cómo, y un cartel
   que sale en cada cobro se acepta sin leer. Pregunta solo lo que es raro: un
   servicio de otro día, que va a otra caja, o un ítem que el ajuste dejó en $0. */
async function confirmarAntesDeGenerar(){
  const f = fechaElegida();
  if(f){
    const [, m, d] = f.split("-");
    const total = tipo === "ticket" ? totalActual : null;
    if(!await preguntar({ titulo: `Se anota el ${Number(d)}/${Number(m)}`,
                          texto: "Va a la caja de ese día y no se imprime.",
                          si: total !== null && formaPago !== "cuenta" ? `Cobrar ${fmt(total)}` : "Anotar" })) return false;
  }
  const comidos = ticket.filter(seLoComeElAjuste).map(l => l.nombre);
  if(comidos.length && !await preguntar({ titulo: "Queda en $0 por el ajuste",
                                          texto: comidos.join(", "), si: "Seguir igual" })) return false;
  return true;
}

/* Si en el ticket hay algún ítem a comisión. De eso depende que haga falta
   decir quién atendió. */
const hayComision = () =>
  ticket.some(l => l.item_id && (CATALOGO.find(i => i.id === l.item_id) || {}).es_comision);

/* El asterisco de "Atendió" se prende solo cuando de verdad es obligatorio. Fijo,
   mentía en la mitad de los cobros. */
function marcarAtendio(){
  const m = $("#reqPeluquero");
  if(m) m.style.display = hayComision() ? "" : "none";
}

// Valida el cliente (obligatorio) y crea el comprobante. Devuelve el objeto creado o null.
async function crearComprobante(cobro = {}){
  const nom=$("#cliente").value.trim();
  if(!nom){ toast("Falta el nombre del cliente"); $("#cliente").focus(); return null; }
  // Solo cuando hay algo a comisión, que es de lo único que sale un sueldo: un
  // shampoo que se lleva no se le atribuye a nadie. Y nunca en el presupuesto,
  // que es un precio que se pasa y no trabajo hecho; si después se convierte en
  // ticket, el "Atendió" se completa desde el detalle del comprobante.
  if(tipo === "ticket" && EMPLEADOS.length && hayComision() && !$("#peluquero").value){
    toast("Elegí quién atendió: hay un trabajo a comisión");
    $("#peluquero").focus(); return null;
  }
  if(tipo === "ticket" && !formaPago){ toast("Elegí cómo paga"); $("#comoPaga").scrollIntoView({block:"center"}); return null; }
 let cliId = clienteIdSel;                     // lo que elegiste del dropdown (o null)

  // Si no elegiste del dropdown, resolvemos por nombre: match exacto, o crear con confirmación.
  if(!cliId){
    const match = CLIENTES.find(c=>c.nombre.toLowerCase()===nom.toLowerCase());
    if(match){
      cliId = match.id;
    } else {
      if(!await preguntar({ titulo: `¿Crear a ${nom}?`, texto: "No está en la lista de clientes.", si: "Crear" })){
        toast("Revisá el nombre del cliente");
        return null;
      }
      const rc=await authFetch("/api/clientes",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({nombre:nom})});
      if(!rc.ok){ toast("No se pudo crear el cliente"); return null; }
      const nuevo=await rc.json();
      cliId = nuevo.id;
      CLIENTES.push({id:nuevo.id, nombre:nom});
    }
  }
  if(!await confirmarAntesDeGenerar()) return null;

  const body={
    tipo,
    cliente_id: cliId,
    cliente_nombre: null,
    peluquero: $("#peluquero").value || null,
    // Al presupuesto la forma no le cambia nada: muestra e imprime las dos listas
    forma_pago: formaPago || "efectivo",
    descuento_pct: descPct,
    descuento_nombre: descNombre,
    mostrar_motivo: true,
    fecha: fechaElegida(),
    lineas: ticket.map(l=>({item_id:l.item_id, nombre: l.nombre, cantidad:l.cantidad,
                            precio_custom: l.precioEditado ? l.precio : null,
                            ajuste_pct: l.ajustePct || 0, ajuste_monto: l.ajusteMonto || 0,
                            ajuste_nombre: l.ajusteNombre || null})),
    extras: EXTRAS,
    aplicar_senas: tipo === "ticket" && SENAS.length > 0,
    ...cobro
  };
  if(!CLAVE){ CLAVE = claveDeCobro(); guardarBorrador(); }
  // Con el tipo adentro: el presupuesto que se armó primero no es el ticket.
  body.clave = CLAVE + "-" + tipo;
  let r;
  try{
    r=await authFetch("/api/comprobantes",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  }catch(e){ toast(SIN_CONEXION); return null; }
  // 409: con esta clave ya entró otro comprobante (se perdió la respuesta y en el
  // medio cambió algo). Hacer uno más es una decisión, no un reintento.
  if(r.status === 409){
    const detalle = (await r.json().catch(()=>({}))).detail || "Este cobro ya había entrado con otros datos.";
    if(!await preguntar({ titulo: "Ya había entrado", texto: detalle, si: "Hacer uno nuevo" })) return null;
    CLAVE = null; guardarBorrador();
    return crearComprobante(cobro);
  }
  if(!r.ok){
    // El backend rechaza fechas futuras o demasiado viejas: conviene decir cuál
    // fue el motivo y no un "no se pudo" que no explica nada.
    let motivo = "No se pudo crear";
    try{ motivo = (await r.json()).detail || motivo; }catch(e){}
    toast(motivo);
    return null;
  }
  const d=await r.json();
  const pref = d.tipo==="ticket" ? "N-" : "P-";
  // dejar a mano el botón para imprimir el comprobante recién creado
  const pu=$("#printUltimo");
  pu.href="/ticket?id="+d.id;
  pu.innerHTML=`${icono("impresora")} Imprimir ${pref}${String(d.numero).padStart(5,"0")}`;
  pu.style.display="block";
  return d;
}


// ---- Buscador de clientes (dropdown propio; guarda el id elegido) ----
let clienteIdSel = null;                        // id del cliente elegido, o null si el nombre es nuevo
const cliInput = $("#cliente"), cliDrop = $("#cliDrop");
let cliTimer;

cliInput.addEventListener("input", ()=>{
  clienteIdSel = null;                          // al tipear se invalida cualquier selección previa
  mostrarNotaCliente("");                       // y la nota deja de corresponder
  if(SENAS.length){ SENAS = []; actualizarTotales(); }
  const term = cliInput.value.trim();
  clearTimeout(cliTimer);
  if(!term){ cliDrop.style.display="none"; return; }
  cliTimer = setTimeout(async ()=>{             // debounce: espera 200ms a que dejes de tipear
    const res = await (await authFetch("/api/clientes?q="+encodeURIComponent(term))).json();
    if(!res.length){ cliDrop.style.display="none"; return; }
    cliDrop.innerHTML = res.slice(0,8).map(c=>{
      // La nota se muestra al elegir, en un renglón propio y apagado: sirve para
      // reconocer al cliente ("mamá de Sofía") sin taparle el nombre.
      const nota = (c.notas||"").trim();
      return `<div class="cli-opt" data-id="${c.id}" data-nom="${esc(c.nombre)}"${nota?` data-nota="${esc(nota)}"`:""}>
        <b>${esc(c.nombre)}</b> <span class="muted">#${c.id}${c.telefono? ' · '+esc(c.telefono) : ''}</span>
        ${nota ? `<span class="cli-nota">${esc(nota)}</span>` : ""}
      </div>`;
    }).join("");
    cliDrop.style.display="block";
  }, 200);
});

cliDrop.addEventListener("click", e=>{          // elegir una opción → guarda el id
  const opt = e.target.closest(".cli-opt"); if(!opt) return;
  clienteIdSel = parseInt(opt.dataset.id);
  cliInput.value = opt.dataset.nom;
  cliDrop.style.display = "none";
  mostrarNotaCliente(opt.dataset.nota || "");
  cargarSenas(true);
});

/* Las señas de peluquería que la clienta tiene libres. El aviso sale al elegirla:
   una seña que aparece DESPUÉS de cobrar es plata que hay que devolver. */
async function cargarSenas(avisar){
  const id = clienteIdSel;
  let libres = [];
  if(id){
    try{ libres = await (await authFetch(`/api/senas?cliente_id=${id}&solo_libres=true&de=pelu`)).json(); }
    catch(e){ libres = []; }
  }
  if(id !== clienteIdSel) return;               // eligieron a otra mientras llegaba
  SENAS = libres;
  if(avisar && SENAS.length)
    toast(`${cliInput.value.trim()} tiene ${fmt(SENAS.reduce((a,s)=>a+valorSena(s),0))} de seña`);
  actualizarTotales();
}

$("#btnSena").onclick = () => {
  const cont = $("#panelSena");
  cont.innerHTML = "";
  cont.appendChild(panelSena(clienteIdSel, clienteIdSel ? cliInput.value.trim() : null,
                             () => cargarSenas(false), "pelu"));
  cont.scrollIntoView({behavior:"smooth", block:"nearest"});
};

/* La nota del cliente elegido queda a la vista mientras se arma el ticket, en
   un renglón chico debajo del campo. No es un cartel ni bloquea nada: si
   decía algo importante ("no le gusta el secado"), está ahí. */
function mostrarNotaCliente(nota){
  const caja = $("#notaCliente");
  if(!caja) return;
  caja.textContent = nota;
  caja.style.display = nota ? "" : "none";
}

document.addEventListener("click", e=>{         // cerrar si clickeás afuera
  if(!cliInput.contains(e.target) && !cliDrop.contains(e.target)) cliDrop.style.display="none";
});

$("#cobrar").onclick = () =>
    formaPago === "mixto"  ? abrirMixto()
  : formaPago === "cuenta" ? dejarACuenta()
  :                          cobrarTodo();

/* Un solo pedido: el backend crea el ticket y lo cobra en la misma transacción.
   Así no queda nunca un ticket creado y sin cobrar si se corta en el medio. */
async function cobrarTodo(){
  disableBotones(true);
  const otroDia = esDeOtroDia();
  const alias = formaPago === "transfer" ? ($("#aliasTransfer").value.trim() || null) : null;
  const d=await crearComprobante({ cobrar:true, alias });
  if(!d){ renderTicket(); return; }
  // Con esta clave ya había entrado el ticket sin cobrar: se perdió la respuesta
  // de "Dejar a cuenta" y después se cobró entero. Se cobra ahora.
  if(d.saldo > 0){
    let r;
    try{
      r=await authFetch("/api/comprobantes/"+d.id+"/pagos",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({monto:d.saldo, saldado:d.saldo, alias, del_servicio:true,
                             forma_pago: formaPago==="efectivo" ? "Efectivo" : "Transferencia",
                             clave: CLAVE + "-todo"})});
    }catch(e){ toast(SIN_CONEXION); renderTicket(); return; }
    if(!r.ok){ toast("Se creó, pero el cobro falló — cobralo desde la cuenta"); limpiar(); return; }
  }
  toast(`${numTicket(d)} cobrado ✓`);
  limpiar();
  if(!otroDia) imprimirComprobante(d.id);
}

const numTicket = d => "N-" + String(d.numero).padStart(5,"0");

/* Con esta clave ya había entrado el ticket cobrado entero: se perdió la respuesta
   del cobro y después se lo dejó a cuenta. No queda nada por cobrar. */
function yaEstabaCobrado(d, otroDia){
  if(!(d.saldo === 0 && d.total_final > 0)) return false;
  toast(`${numTicket(d)} ya estaba cobrado`);
  limpiar();
  if(!otroDia) imprimirComprobante(d.id);
  return true;
}

/* A cuenta, con o sin algo que deja hoy: el ticket y ese abono entran en el
   mismo pedido. Cuánto tapa lo que deja lo calcula el backend. */
async function dejarACuenta(){
  if(!ticketListo()) return;
  disableBotones(true);
  const otroDia = esDeOtroDia();
  const monto = montoDeja();
  const deja = monto > 0 ? { monto, forma: formaAbono,
                             alias: formaAbono === "transfer" ? ($("#aliasTransfer").value.trim() || null) : null } : null;
  const d=await crearComprobante(deja ? { deja } : {});
  if(!d){ renderTicket(); return; }
  if(yaEstabaCobrado(d, otroDia)) return;
  toast(`${numTicket(d)} a cuenta · debe ${fmt(d.saldo)}`);
  limpiar();
  // Se imprime igual: el papel dice cuánto debe y es el respaldo de la deuda.
  if(!otroDia) imprimirComprobante(d.id);
}

$("#crearPresu").onclick=async()=>{
  disableBotones(true);
  const otroDia = esDeOtroDia();
  const d=await crearComprobante();
  if(!d){ renderTicket(); return; }
  toast(`P-${String(d.numero).padStart(5,"0")} creado`);
  limpiar();
  // El presupuesto también sale solo: es justamente el papel que se lleva el
  // cliente para pensarlo.
  if(!otroDia) imprimirComprobante(d.id);
};

function limpiar(){
  // La fecha vuelve a hoy sí o sí. Si quedara pegada, el servicio siguiente se
  // cargaría sin querer en el día viejo y a nadie se le ocurriría mirar ahí.
  ticket=[]; $("#cliente").value=""; clienteIdSel=null; SENAS=[]; $("#peluquero").value="";
  if(hayOtroDia()){ $("#fechaServicio").value=""; $("#otroDiaBox").open=false; }
  pintarOtroDia();
  $("#descuento").value=""; descPct=0; descNombre=null;
  $("#aliasTransfer").value=""; $("#dejaMonto").value="";
  formaPago=""; formaAbono="efectivo"; pintarFormas();
  EXTRAS=[]; renderExtras(); $("#extrasBox").open=false;
  $("#panelMixto").style.display="none";
  CLAVE = null;
  localStorage.removeItem(BORRADOR_KEY);
  renderTicket();
}

async function abrirMixto(){
  if(!ticketListo()) return;
  mxDeudaActual = totalActual;                 // deuda a precio transfer, tomada de la pantalla
  $("#mxDeuda").textContent = fmt(totalActual);
  $("#mxEfectivo").value = "";
  $("#mxAlias").value = "";
  $("#mxResumen").style.display = "none";
  $("#mxAviso").style.display = "none";
  $("#mxRegistrar").disabled = true;
  $("#panelMixto").style.display = "block";
  actualizarAcciones();
  $("#mxEfectivo").focus();
}

function calcularMixto(){
  const D = mxDeudaActual;                          
  const E = parseInt($("#mxEfectivo").value)||0;    
  const aviso = $("#mxAviso");
  // Deuda cubierta: la misma cuenta que saldado_por_efectivo() en main.py, con la
  // proporción del ticket entero: con seña, D es lo que queda y no el total.
  const saldoEf = totalEfLista >= totalTrLista ? D : Math.ceil(D * totalEfLista / totalTrLista);
  const efvoBruto = E >= saldoEf ? D : Math.ceil(E * totalTrLista / totalEfLista);

  let error = "";
  if(E <= 0)              error = "Poné cuánto paga en efectivo.";
  else if(efvoBruto >= D) error = `El efectivo cubre toda la deuda — usá cobro en efectivo, no mixto.`;

  if(error){
    aviso.textContent = error;
    aviso.style.display = "block";
    $("#mxResumen").style.display = "none";
    $("#mxRegistrar").disabled = true;
    return null;
  }

  aviso.style.display = "none";
  $("#mxResumen").style.display = "block";

  const T    = D - efvoBruto;                        // lo que queda va por transferencia
  const desc = efvoBruto - E;                        // descuento = deuda cubierta − plata real
  const totalCobrar = T + E;
  const pct  = Math.round(desc / efvoBruto * 100); 

  $("#mxMonEfvoReal").textContent  = fmt(E);
  $("#mxSubEfvo").textContent     = `equivale a ${fmt(efvoBruto)} de deuda (−${pct}%)`;
  $("#mxMonTransfer").textContent  = fmt(T);
  $("#mxTotal").textContent        = fmt(totalCobrar);

  $("#mxRegistrar").disabled = false;
  return { D, T, efvoBruto, E, desc };               
}


$("#mxEfectivo").oninput = calcularMixto;

$("#mxRegistrar").onclick=async()=>{
  $("#mxRegistrar").disabled = true;                 // evitar doble click y duplicados
  const E = parseInt($("#mxEfectivo").value)||0;
  const alias = $("#mxAlias").value.trim() || null;

  const otroDia = esDeOtroDia();
  // Un solo pedido: el ticket y sus dos abonos entran juntos o no entra nada.
  // Cuánto tapa el efectivo lo calcula el backend; la transferencia es el resto.
  const d = await crearComprobante({ mixto: { efectivo: E, alias } });
  if(!d){ $("#mxRegistrar").disabled=false; return; }
  toast("Pago mixto registrado ✓");

  $("#panelMixto").style.display="none";
  limpiar();
  if(!otroDia) imprimirComprobante(d.id);
};



/* ---- Ticket a medio cargar ----
   El borrador se guarda solo en cada cambio y se restaura al volver, así que no
   hay nada que preguntar al salir: el aviso es una marca en la pantalla y otra
   en el menú, que se ven desde cualquier lado y se van solas al cobrar. */
function hayTicketSinCobrar(){
  return ticket.length > 0 || EXTRAS.length > 0;
}

/* La marca de borrador vive en el MENÚ, no acá: en facturar el ticket está a la
   vista y el cartel repetía lo que ya se ve. En las otras pantallas sí hace
   falta, que es donde uno se olvida de que dejó algo sin cobrar. */
function pintarAvisoBorrador(){
  if(window.marcarBorradorEnMenu) window.marcarBorradorEnMenu();
}

document.querySelectorAll(".od-btn").forEach(b => b.insertAdjacentHTML("afterbegin", icono("calendario")));
init();
engancharBarraCobro({ barra: $("#barraCobro"), botones: [$("#cobrar"), $("#crearPresu")],
                      total: () => $("#total").textContent, cantidad: () => ticket.length,
                      observar: $("#totales").closest(".card") });
