/* Sueldos. La empleada entra con su código y ve lo que le toca: carga su horario
   de cada día, cuánto duró cada trabajo y
   pide un adelanto o se lleva un producto. La dueña paga lo trabajado hasta un
   día, a varias juntas. La cuenta la hace siempre el servidor. */
requireLogin(); pintarNav(); ajustarPorRol();

const $=s=>document.querySelector(s);
const fmt=n=>(n < 0 ? "−$" : "$")+Math.abs(n||0).toLocaleString("es-AR");
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function toast(m){const t=$("#toast");t.textContent=m;t.classList.add("show");setTimeout(()=>t.classList.remove("show"),2600);}

/* Con el usuario empleado, la pantalla se abre con un código por persona. El
   permiso vive en memoria y no en localStorage: se pide en cada entrada, así el
   que agarra la tablet después no encuentra la sesión de la otra. El candado de
   verdad lo pone el servidor. La dueña no pasa por acá. */
let PERMISO = null, YO = null;

async function pedir(url, opts){
  opts = opts || {};
  if(PERMISO) opts.headers = Object.assign({}, opts.headers || {}, {"X-Sueldo": PERMISO});
  const r = await authFetch(url, opts);
  // 403 en esta pantalla es siempre lo mismo: el permiso no vale más. En vez de
  // dejar a la vista números que ya no se pueden guardar, se pide el código.
  if(r.status === 403 && PERMISO) cerrarPuerta("Se venció el rato. Poné tu código de nuevo.");
  return r;
}

const DUENO = esDueno();
let EMPLEADOS = [], ITEMS = [];
// El resumen de cada empleada que está en pantalla, por id: la dueña ve varias.
let RES = {};

/* Las horas se muestran como las dice la gente ("8 h 30"), nunca en decimales.
   Adentro siempre son minutos enteros, que es lo que se guarda. */
function hhmm(min){
  min = Math.max(0, min|0);
  const h = Math.floor(min/60), m = min%60;
  if(!h) return m + " min";
  return h + " h" + (m ? " " + String(m).padStart(2,"0") : "");
}

/* La fecha de hoy en argentino, sin pasar por toISOString(): eso pasa a UTC y
   después de las 21 devuelve el día siguiente. */
function hoyArg(){
  const d = new Date(Date.now() - 3*3600*1000);
  return d.toISOString().slice(0,10);
}
function sumarDias(iso, n){
  const [a, m, d] = iso.split("-").map(Number);
  const f = new Date(Date.UTC(a, m - 1, d + n));
  return f.toISOString().slice(0, 10);
}
const DIAS = ["Domingo","Lunes","Martes","Miércoles","Jueves","Viernes","Sábado"];
function diaDe(iso){
  if(!iso) return "";
  const [a,m,d] = iso.split("-").map(Number);
  return DIAS[new Date(a, m-1, d).getDay()];
}
const dm = iso => { const [, m, d] = iso.split("-").map(Number); return `${d}/${m}`; };
const diaCorto = iso => `${diaDe(iso).slice(0, 3)} ${dm(iso)}`;
const diaLargo = iso => `${diaDe(iso).toLowerCase()} ${dm(iso)}`;
const pesos = v => aPesos(v);
const plural = (n, uno, varios) => `${n} ${n === 1 ? uno : varios}`;

async function arranque(){
  EMPLEADOS = await (await pedir("/api/empleados" + (DUENO ? "?todos=true" : ""))).json();
  // Ordenados por nombre: el desplegable se usa buscando uno puntual.
  ITEMS = (await (await pedir("/api/sueldos/items-comision")).json())
    .sort((a, b) => a.nombre.localeCompare(b.nombre, "es"));
  await refrescar();
}

/* Después de cualquier cambio se vuelve a leer todo del servidor: la cuenta la
   hace él, y repetirla acá sería tener dos versiones del sueldo. */
async function refrescar(){
  if(DUENO) await cargarDuena(); else await cargarEmpleada();
}

/* ======================= la dueña: pagar ======================= */

// Quién está tildado para pagar. Sin marca, la que tiene algo para cobrar va tildada.
let MARCAS = {};
// Lo que se acaba de pagar, para decirlo en la fila hasta que se recargue.
let RECIEN = {};
let LIQS = null, VER_TODO_PAGADO = false, VER_TODO_COBRADO = false;
const DETALLES = new Map();
const ABIERTOS = new Set();

async function cargarDuena(){
  RES = await pendientesHasta(EMPLEADOS.map(e => e.id), hoyArg());
  LIQS = porPago(await (await pedir("/api/sueldos/liquidaciones?limite=300")).json());
  pintarDuena();
}

async function pendientesHasta(ids, hasta){
  const res = await Promise.all(ids.map(async id =>
    (await pedir(`/api/sueldos/pendiente?empleado_id=${id}&hasta=${hasta}`)).json()));
  return Object.fromEntries(res.map(r => [r.empleado.id, r]));
}

/* Lo que no deja pagarle hasta ese día, y lo que se avisa pero no frena. Si lo
   único que falta es el horario del último día, se arregla pagando hasta el anterior. */
function estadoDe(r){
  const frena = [], avisa = [];
  r.dias_sin_horas.forEach(f => frena.push(f === hoyArg() ? "Le falta el horario de hoy" : `Le falta el horario del ${diaCorto(f).toLowerCase()}`));
  if(r.sin_tiempo) frena.push(r.sin_tiempo === 1 ? "Un trabajo sin duración" : `${r.sin_tiempo} trabajos sin duración`);
  if(r.minutos_pagados && !r.valor_hora && !r.fijo_semanal) frena.push("Sin valor hora");
  if(!r.ganado) frena.push("Nada para pagar");
  else if(r.total <= 0) frena.push(`Los adelantos cubren todo: quedan ${fmt(-r.total)} para el próximo pago`);
  if(r.sin_respaldo) avisa.push(r.sin_respaldo === 1 ? "Un día con horario y sin ningún trabajo" : `${r.sin_respaldo} días con horario y sin trabajos`);
  const soloElUltimo = frena.length === 1 && r.dias_sin_horas.length === 1 && r.dias_sin_horas[0] === r.hasta;
  return { frena, avisa, soloElUltimo };
}

function filasDuena(){
  // A las dadas de baja y a las que no cobran se las ve SOLO si les quedó algo:
  // mientras haya plata pendiente hay que pagársela.
  return EMPLEADOS
    .filter(e => RES[e.id] && ((e.activo !== false && e.cobra_sueldo) || !RES[e.id].vacio || RECIEN[e.id]))
    .map(e => {
      const r = RES[e.id], hay = r.ganado > 0 && r.total > 0;
      return { e, r, ...estadoDe(r), hay, marcada: hay && MARCAS[e.id] !== false };
    });
}

/* La tabla es todo lo pendiente hasta hoy. Las casillas solo eligen a quién: el
   período se elige en el cartel, y lo que frena se resuelve ahí. */
function pintarDuena(){
  const filas = filasDuena(), elegidas = filas.filter(f => f.marcada && !RECIEN[f.e.id]);
  const debe = filas.reduce((a, f) => a + Math.max(f.r.total, 0), 0);
  // Desde el período más viejo sin pagar, que es de donde viene lo que se debe.
  const inicios = filas.filter(f => f.hay && f.r.inicio <= f.r.hasta).map(f => f.r.inicio).sort();
  const debeRot = inicios.length ? `Se debe del ${diaCorto(inicios[0]).toLowerCase()} a hoy`
                : "Nada pendiente";
  $("#cardPagar").innerHTML = `
    <div class="card-head con-datos"><div class="titulo"><h2>Pagar sueldos</h2></div>
      <div class="kpis"><div class="kpi"><span class="lbl">${debeRot}</span>
        <span class="val">${fmt(debe)}</span></div></div></div>
    ${filas.length ? `<div class="pagos">
      <div class="pcab"><span><input type="checkbox" id="todas" aria-label="Marcar todas"></span><span>Empleada</span>
        <span>Comisiones</span><span>Horas</span><span>Descuentos</span><span>A pagar</span></div>
      ${filas.map(filaPago).join("")}
    </div>
    <div class="pie-pago">
      <button class="b-ok" id="pagar"${elegidas.length ? "" : " disabled"}>${elegidas.length
        ? `Pagar sueldos a ${elegidas.length === 1 ? elegidas[0].e.nombre : elegidas.length + " empleadas"}`
        : "Elegí a quién pagarle"}</button>
    </div>` : `<div class="vacio"><b>No hay nadie que cobre sueldo</b>Se marca en Valores y comisiones.</div>`}`;

  const P = $("#cardPagar");
  P.querySelectorAll(".prow input[type=checkbox]").forEach(x => x.onchange = () => { MARCAS[x.dataset.id] = x.checked; pintarDuena(); });
  const pagables = filas.filter(f => f.hay && !RECIEN[f.e.id]), todas = $("#todas");
  if(todas){
    todas.disabled = !pagables.length;
    todas.checked = pagables.length > 0 && pagables.every(f => f.marcada);
    todas.indeterminate = !todas.checked && pagables.some(f => f.marcada);
    todas.onchange = () => { pagables.forEach(f => MARCAS[f.e.id] = todas.checked); pintarDuena(); };
  }
  P.querySelectorAll(".prow .quien").forEach(b => b.onclick = () => {
    const k = "emp" + b.dataset.id; ABIERTOS.has(k) ? ABIERTOS.delete(k) : ABIERTOS.add(k); pintarDuena();
  });
  const pagar = $("#pagar");
  if(pagar) pagar.onclick = () => cartelPagar(elegidas.map(f => f.e));
  enganchar(P);
  pintarPagado();
}

// Lo de la columna de horas: las horas, y el fijo por semana de la que cobra uno.
const horasYFijo = r => !r.fijo_semanal ? hhmm(r.minutos_pagados)
  : `fijo, ${plural(r.semanas_fijo, "semana", "semanas")}${r.minutos_pagados ? " + " + hhmm(r.minutos_pagados) : ""}`;

function filaPago(f){
  const { e, r } = f;
  if(RECIEN[e.id] !== undefined) return `<div class="pfila"><div class="prow apagada"><span></span>
      <span class="quien-fija">${esc(e.nombre)}</span>
      <span class="n recien"><span class="aviso ok">Pagado recién</span></span><span class="n total">${fmt(RECIEN[e.id])}</span></div></div>`;
  const k = "emp" + e.id, abierto = ABIERTOS.has(k);
  return `<div class="pfila${abierto ? " abierta" : ""}"><div class="prow${f.hay ? "" : " apagada"}">
      <input type="checkbox" data-id="${e.id}" aria-label="Pagarle a ${esc(e.nombre)}"${f.marcada ? " checked" : ""}${f.hay ? "" : " disabled"}>
      <span><button class="quien" data-id="${e.id}" aria-expanded="${abierto}">${esc(e.nombre)}${icono("flecha")}</button>
        <span class="desde">${r.inicio > r.hasta ? "pagado hasta hoy" : diaCorto(r.inicio).toLowerCase() + " a hoy"} · ${
          hhmm(r.minutos_total)} en el local</span></span>
      <span class="n"><span class="rot-movil">Comisiones <small>${plural(r.trabajos, "trabajo", "trabajos")}</small></span>${fmt(r.total_comisiones)}<small class="esc">${plural(r.trabajos, "trabajo", "trabajos")} · ${hhmm(r.minutos_comision)}</small></span>
      <span class="n"><span class="rot-movil">Horas <small>${horasYFijo(r)}</small></span>${fmt(r.total_horas + r.total_fijo)}<small class="esc">${horasYFijo(r)}</small></span>
      <span class="n${r.descuentos ? " resta" : ""}"><span class="rot-movil">Descuentos</span>${r.descuentos ? fmt(-r.descuentos) : "—"}</span>
      <span class="n total">${fmt(Math.max(r.total, 0))}</span></div>
    ${f.hay && (f.frena.length || f.avisa.length) ? `<div class="avisos">${f.frena.map(t => `<span class="aviso frena">${esc(t)}</span>`).join("")}${
      f.avisa.map(t => `<span class="aviso">${esc(t)}</span>`).join("")}</div>` : ""}
    ${abierto ? `<div class="pdetalle">
      ${dibujarDias([...r.dias].reverse(), r) || `<div class="vacio-chico">No hay días sin cobrar.</div>`}
      ${r.movimientos.length ? `<div class="sub-movs">${movsHTML(r)}</div>` : ""}
      <div class="acc-emp">
        <button class="b-out btn-chico dar-adelanto" data-emp="${e.id}">+ Adelanto</button>
        <button class="b-out btn-chico dar-producto" data-emp="${e.id}">+ Producto</button>
      </div>
    </div>` : ""}
  </div>`;
}

/* El cartel de pagar. "Desde" lo pone cada una (el día después de su último
   pago) y "Hasta" viene con hoy; una sola puede ir hasta otro día o quedar
   afuera. Los montos se piden al servidor para el período elegido. */
function cartelPagar(emps){
  const hoy = hoyArg();
  let hasta = hoy, res = {}, listas = [];
  const propio = {};          // {hasta} o {fuera}, de a una
  const formas = {};          // la forma elegida de cada una sobrevive a redibujar
  const desdes = [...new Set(emps.map(e => RES[e.id].inicio))].sort();
  cartelForm({ titulo: "Pagar sueldos", si: "Pagar", clase: "pagar",
    cuerpo: `<div class="periodo">
        <div class="campo"><label>Desde</label><div class="fijo">${desdes.length === 1
          ? `${diaDe(desdes[0])} ${dm(desdes[0])}` : "El de cada una, abajo"}</div></div>
        <div class="campo"><label for="pHasta">Hasta</label><input type="date" id="pHasta" value="${hoy}" max="${hoy}"></div>
      </div>
      <div id="pFilas"></div>
      <div class="dia-caja"><label for="fechaPago">Día de la caja</label>
        <input type="date" id="fechaPago" value="${hoy}" max="${hoy}"></div>
      <p class="sale" id="sale"></p>`,
    alAbrir: async (fondo, si) => {
      const caja = fondo.querySelector("#pFilas");
      // Solo dibuja la última: cambiar el "Hasta" dos veces seguidas no mezcla los dos pedidos.
      let turno = 0;
      const cargar = async () => {
        const mio = ++turno, porFecha = {}, nuevo = {};
        emps.forEach(e => { const h = (propio[e.id] || {}).hasta || hasta; (porFecha[h] = porFecha[h] || []).push(e.id); });
        for(const [h, ids] of Object.entries(porFecha)) Object.assign(nuevo, await pendientesHasta(ids, h));
        if(mio !== turno) return;
        res = nuevo;
        dibujar();
      };
      const dibujar = () => {
        listas = [];
        let frenadas = 0;
        caja.innerHTML = emps.map(e => {
          const p = propio[e.id] || {}, nombre = esc(e.nombre);
          if(p.fuera) return `<div class="pago-emp fuera"><div class="cab"><b>${nombre}</b><small>queda para otro pago</small>
            <button type="button" class="b-out btn-chico vuelve" data-id="${e.id}">Volver a sumarla</button></div></div>`;
          const r = res[e.id], est = estadoDe(r);
          const periodo = r.inicio > r.hasta ? "" : `${diaCorto(r.inicio).toLowerCase()} a ${diaCorto(r.hasta).toLowerCase()}`;
          if(est.frena.length){
            frenadas++;
            const anterior = sumarDias(r.hasta, -1);
            return `<div class="pago-emp frenada"><div class="cab"><b>${nombre}</b><small>${periodo}</small></div>
              <div class="avisos">${est.frena.map(t => `<span class="aviso frena">${esc(t)}</span>`).join("")}</div>
              <div class="arreglos">${est.soloElUltimo ? `<button type="button" class="b-out btn-chico hasta-ant" data-id="${e.id}" data-h="${anterior}">Pagar hasta ${diaCorto(anterior).toLowerCase()}</button>` : ""}
                <button type="button" class="b-out btn-chico saca" data-id="${e.id}">Sacarla de este pago</button></div></div>`;
          }
          listas.push({ e, r });
          return `<div class="pago-emp"><div class="cab"><b>${nombre}</b><small>${periodo}${p.hasta ? " · solo ella" : ""}</small>
              <span class="plata">${fmt(r.total)}</span></div>
            ${est.avisa.length ? `<div class="avisos">${est.avisa.map(t => `<span class="aviso">${esc(t)}</span>`).join("")}</div>` : ""}
            ${formasHTML("p" + e.id, (formas[e.id] || {}).forma || "Efectivo")}</div>`;
        }).join("");
        const act = () => {
          let ef = 0, tr = 0, ok = true;
          listas.forEach(({ e, r }) => {
            const st = formas[e.id], t = r.total;
            if(!st) return;
            if(st.forma === "Efectivo") ef += t;
            else if(st.forma === "Transferencia") tr += t;
            else { ef += st.ef; tr += t - st.ef; ok = ok && formaLista(st, t); }
          });
          const f = fondo.querySelector("#fechaPago").value || hoy;
          fondo.querySelector("#sale").innerHTML = listas.length
            ? `Sale de la caja ${f === hoy ? "de hoy" : "del " + dm(f)}: <b>${fmt(ef)}</b> en efectivo${tr ? ` y <b>${fmt(tr)}</b> por transferencia` : ""}.` : "";
          si.disabled = !ok || !listas.length || frenadas > 0;
          si.textContent = frenadas ? "Falta resolver" : listas.length ? `Pagar ${fmt(ef + tr)}` : "Pagar";
        };
        listas.forEach(({ e, r }) => {
          const antes = formas[e.id];
          formas[e.id] = engancharFormas(fondo, "p" + e.id, () => r.total, act);
          if(antes && antes.forma === "Mixto" && antes.ef){
            const inp = fondo.querySelector(`[data-mixto="p${e.id}"] input`);
            inp.value = String(antes.ef); inp.dispatchEvent(new Event("input"));
          }
        });
        caja.querySelectorAll(".hasta-ant").forEach(b => b.onclick = () => { propio[b.dataset.id] = { hasta: b.dataset.h }; cargar(); });
        caja.querySelectorAll(".saca").forEach(b => b.onclick = () => { propio[b.dataset.id] = { fuera: true }; dibujar(); });
        caja.querySelectorAll(".vuelve").forEach(b => b.onclick = () => { delete propio[b.dataset.id]; cargar(); });
        fondo.querySelector("#fechaPago").onchange = act;
        act();
      };
      fondo.querySelector("#pHasta").onchange = ev => {
        hasta = ev.target.value && ev.target.value <= hoy ? ev.target.value : hoy;
        Object.keys(propio).forEach(id => { if(propio[id].hasta) delete propio[id]; });
        cargar();
      };
      si.disabled = true;
      res = Object.fromEntries(emps.map(e => [e.id, RES[e.id]]));
      dibujar();
    },
    alSi: async fondo => {
      if(!listas.length) return false;
      const cuerpo = { hasta, fecha: fondo.querySelector("#fechaPago").value || hoy,
        pagos: listas.map(({ e, r }) => ({ empleado_id: e.id, hasta: r.hasta, forma_pago: formas[e.id].forma,
                                          efectivo: formas[e.id].forma === "Mixto" ? formas[e.id].ef : null })) };
      const r = await pedir("/api/sueldos/pagar", { method: "POST",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify(cuerpo) });
      if(!r.ok){ toast((await r.json().catch(() => ({}))).detail || "No se pudo pagar"); return false; }
      const d = await r.json();
      listas.forEach(({ e, r }) => RECIEN[e.id] = r.total);
      toast(`Pagado. ${d.pagos.length === 1 ? "Quedó el egreso" : "Quedaron los egresos"} en la caja`);
      await cargarDuena();
    }});
}

/* Lo ya pagado, por día de pago: "qué pagué el viernes", con cada una adentro y
   cada una abierta día por día. Una lista plana mezcla semanas y personas. */
function pintarPagado(){
  const caja = $("#cardPagado");
  if(!LIQS || !LIQS.length){ caja.innerHTML = ""; return; }
  const por = {};
  LIQS.forEach(l => { const f = l.pagado; (por[f] = por[f] || { fecha: f, liqs: [] }).liqs.push(l); });
  const grupos = Object.values(por).sort((a, b) => b.fecha.localeCompare(a.fecha));
  const lista = VER_TODO_PAGADO ? grupos : grupos.slice(0, 4);
  caja.innerHTML = `<div class="card-head"><h2>Ya pagado</h2></div>
    ${lista.map(g => {
      const k = "pago" + g.fecha, ab = ABIERTOS.has(k), t = g.liqs.reduce((a, l) => a + l.total, 0);
      const l0 = g.liqs[0];
      return `<div class="hist${ab ? " abierto" : ""}"><button class="hist-fila" data-k="${k}" aria-expanded="${ab}">
          <span><b>${diaDe(g.fecha)} ${dm(g.fecha)}</b><span class="det">${plural(g.liqs.length, "empleada", "empleadas")}${
            l0.desde ? ` · ${diaCorto(l0.desde).toLowerCase()} a ${diaCorto(l0.hasta).toLowerCase()}` : ""}</span></span>
          <span class="plata">${fmt(t)}</span><span class="flecha">${icono("flecha")}</span></button>
        ${ab ? `<div class="hist-cuerpo">${g.liqs.map(l => cobroHTML(l, l.empleado)).join("")}</div>` : ""}</div>`;
    }).join("")}
    ${!VER_TODO_PAGADO && grupos.length > 4 ? `<p class="ver-mas"><button class="b-out btn-chico" id="verMasPagado">Ver ${grupos.length - 4} más</button></p>` : ""}`;
  const mas = $("#verMasPagado");
  if(mas) mas.onclick = () => { VER_TODO_PAGADO = true; pintarPagado(); };
  engancharHistorial(caja, pintarPagado);
}

/* ======================= la empleada ======================= */

let D = null;
async function cargarEmpleada(){
  D = await (await pedir("/api/sueldos/pendiente?empleado_id=" + YO)).json();
  RES = { [YO]: D };
  if(!LIQS) LIQS = porPago(await (await pedir("/api/sueldos/liquidaciones?limite=200")).json());
  pintarEmpleada();
}

/* No ve semanas: ve cuánto le toca, el día de hoy y la lista de los días que
   todavía no cobró. */
function pintarEmpleada(){
  const dias = [...D.dias].reverse();
  const conAlgo = dias.some(d => d.minutos || d.trabajos.length);
  $("#totales").innerHTML = `<div class="cuenta">
    <div class="grande"><span class="lbl">Te toca cobrar</span><span class="val">${fmt(Math.max(D.total, 0))}</span>
      <span class="desde">${D.inicio > D.hasta ? "pagado hasta hoy" : "desde el " + diaLargo(D.inicio)}</span></div>
    <div class="renglones">
      <div class="r"><span>Comisiones <small>${plural(D.trabajos, "trabajo", "trabajos")} · ${hhmm(D.minutos_comision)}</small></span><span>${fmt(D.total_comisiones)}</span></div>
      <div class="r"><span>Horas <small>${hhmm(D.minutos_pagados)}${D.valor_hora ? ` a ${fmt(D.valor_hora)}` : ""}</small></span><span>${fmt(D.total_horas)}</span></div>
      ${D.fijo_semanal ? `<div class="r"><span>Fijo <small>${D.semanas_fijo
          ? `${plural(D.semanas_fijo, "semana", "semanas")} a ${fmt(D.fijo_semanal)}` : "se suma el viernes"}</small></span><span>${fmt(D.total_fijo)}</span></div>` : ""}
      ${D.adelantos ? `<div class="r resta"><span>Adelantos</span><span>${fmt(-D.adelantos)}</span></div>` : ""}
      ${D.productos ? `<div class="r resta"><span>Productos</span><span>${fmt(-D.productos)}</span></div>` : ""}
      ${D.en_espera ? `<div class="r falta-r"><span>Sin contar <small>${D.sin_tiempo} sin duración</small></span><span>${fmt(D.en_espera)}</span></div>` : ""}
      <div class="r total"><span>Te toca</span><span>${fmt(D.total)}</span></div>
    </div></div>`;
  const hoy = dias.find(d => d.fecha === hoyArg());
  $("#cuerpo").innerHTML = `
    ${hoy && !hoy.horas_pagadas ? tarjetaHoy(hoy) : ""}
    <div class="acciones">
      <button class="accion dar-adelanto" data-emp="${YO}">${icono("billete")}<span>Pedir un adelanto<small>Sale de la caja y se descuenta</small></span></button>
      <button class="accion dar-producto" data-emp="${YO}">${icono("bolsa")}<span>Me llevo un producto<small>Del inventario, al precio que pagás</small></span></button>
    </div>
    <div class="seccion-h"><h3>Días</h3>${conAlgo ? `<span>${hhmm(D.minutos_total)} en el local</span>` : ""}</div>
    ${dibujarDias(dias, D) || `<div class="vacio-chico">No tenés nada pendiente.</div>`}
    ${D.movimientos.length ? `<div class="seccion-h"><h3>Adelantos y productos</h3></div>${movsHTML(D)}` : ""}
    <div id="cobrado"></div>`;
  enganchar($("#cuerpo"));
  pintarCobrado();
}

/* Plegado: es la historia, y lo que se mira todos los días está arriba. Al
   abrir un cobro se ve día por día, que es lo que ella cruza con su cuaderno. */
function pintarCobrado(){
  const caja = $("#cobrado");
  if(!caja) return;
  if(!LIQS.length){ caja.innerHTML = ""; return; }
  const ult = LIQS[0], fu = ult.pagado;
  const lista = VER_TODO_COBRADO ? LIQS : LIQS.slice(0, 6);
  caja.innerHTML = `<details class="cobrado"${ABIERTOS.has("cobrado") ? " open" : ""}>
    <summary><h3>Lo que ya cobraste</h3><span>último: ${diaLargo(fu)}, ${fmt(ult.total)}</span>${icono("flecha")}</summary>
    ${lista.map(l => cobroHTML(l)).join("")}
    ${!VER_TODO_COBRADO && LIQS.length > 6
      ? `<p class="ver-mas"><button class="b-out btn-chico" id="verMasCobrado">Ver ${LIQS.length - 6} más</button></p>` : ""}
  </details>`;
  caja.querySelector("details").ontoggle = ev => ev.target.open ? ABIERTOS.add("cobrado") : ABIERTOS.delete("cobrado");
  const mas = $("#verMasCobrado");
  if(mas) mas.onclick = () => { VER_TODO_COBRADO = true; pintarCobrado(); };
  engancharHistorial(caja, pintarCobrado);
}

/* ======================= lo pagado, común a las dos ======================= */

const porPago = ls => ls.sort((a, b) => b.pagado.localeCompare(a.pagado) || b.id - a.id);
const formaTexto = f => !f ? "" : f === "Mixto" ? "mixto" : "en " + f.toLowerCase();

// Un cobro. Con `nombre`, la fila dice de quién es: es la lista de la dueña.
function cobroHTML(l, nombre){
  const dia = l.pagado;
  const det = [nombre ? null : (l.desde ? `${diaCorto(l.desde).toLowerCase()} a ${diaCorto(l.hasta).toLowerCase()}` : null),
               formaTexto(l.forma_pago) || null,
               l.descuentos ? `menos ${fmt(l.descuentos)} de descuentos` : null,
               l.parcial ? "pago parcial" : null].filter(Boolean).join(" · ");
  return `<div class="hist${nombre ? " hist-emp" : ""}"><button class="hist-fila" data-liq="${l.id}">
      <span><b>${nombre ? esc(nombre) : `${diaDe(dia)} ${dm(dia)}`}</b><span class="det">${det}</span></span>
      <span class="plata">${fmt(l.total)}</span><span class="flecha">${icono("flecha")}</span></button></div>`;
}

function engancharHistorial(caja, repintar){
  caja.querySelectorAll(".hist-fila").forEach(b => b.onclick = async () => {
    if(b.dataset.liq){ verCobro(LIQS.find(l => l.id === Number(b.dataset.liq))); return; }
    const k = b.dataset.k;
    ABIERTOS.has(k) ? ABIERTOS.delete(k) : ABIERTOS.add(k);
    repintar();
  });
}

// El detalle entero de un cobro, en un panel: es largo y se lee, no se toca.
async function verCobro(l){
  const k = "liq-" + l.id;
  if(!DETALLES.has(k)){
    const r = await pedir("/api/sueldos/liquidaciones/" + l.id);
    if(!r.ok){ toast("No se pudo abrir ese cobro"); return; }
    DETALLES.set(k, await r.json());
  }
  const pagado = `${diaDe(l.pagado)} ${dm(l.pagado)}`;
  const periodo = l.desde ? `${diaCorto(l.desde).toLowerCase()} a ${diaCorto(l.hasta).toLowerCase()}` : "";
  const det = DETALLES.get(k);
  const p = abrirPanel({
    titulo: DUENO ? `${l.empleado} · ${pagado}` : `Cobro del ${pagado.toLowerCase()}`,
    sub: periodo ? `Lo trabajado del ${periodo}` : "",
    cuerpo: detalleCobro(det),
    pie: `${det.se_puede_recortar ? `<button type="button" class="b-out" id="cRecortar">Cambiar hasta</button>` : ""}
      <span class="separa"></span><button type="button" class="b-out" id="cCerrar">Cerrar</button>`,
  });
  p.$("#cCerrar").onclick = p.cerrar;
  if(det.se_puede_recortar) p.$("#cRecortar").onclick = async () => {
    if(await recortarCobro(l)){ DETALLES.delete(k); p.cerrar(); }
  };
  p.panel.querySelectorAll("button.cd-fila").forEach(b => b.onclick = () => {
    const abre = b.getAttribute("aria-expanded") !== "true";
    b.setAttribute("aria-expanded", abre);
    b.parentElement.classList.toggle("abierto", abre);
    b.nextElementSibling.hidden = !abre;
  });
}

/* Un pago que se hizo con un día de más. Los días que salen vuelven a pendiente
   y lo que se cobró por ellos queda de adelanto: la plata ya salió. */
async function recortarCobro(l){
  const r = await pedir(`/api/sueldos/liquidaciones/${l.id}/recortes`);
  const opciones = r.ok ? await r.json() : [];
  if(!opciones.length){ toast("No hay otro día en que pueda terminar este pago"); return false; }
  const dias = o => o.dias.length ? o.dias.map(d => diaCorto(d).toLowerCase()).join(", ") : "días en blanco";
  const res = await preguntar({
    titulo: `¿Hasta qué día era el pago de ${l.empleado}?`,
    texto: `Estaba hasta el ${diaLargo(l.hasta)}.`,
    si: "Cambiar hasta", pideTexto: true, soloOpciones: true, plegado: true,
    opciones: ["Se incluyó un día de más", "Ese día va en el próximo pago", "Se eligió mal la fecha"],
    elegir: opciones.map(o => ({
      valor: o.hasta, titulo: diaCorto(o.hasta).toLowerCase(),
      texto: o.de_mas
        ? `Vuelve a pendiente: ${dias(o)}. **Cobró ${fmt(o.de_mas)} de más: queda de adelanto** y el pago pasa a ${fmt(o.total)}.`
        : `Vuelve a pendiente: ${dias(o)}. La plata no cambia.`,
    })),
  });
  if(!res || !res.eleccion) return false;
  const ok = await mandar(`/api/sueldos/liquidaciones/${l.id}/recortar`, "POST", {hasta: res.eleccion, motivo: res.texto});
  if(ok) toast(`El pago de ${l.empleado} quedó hasta el ${diaLargo(res.eleccion)}`);
  return ok;
}

// Un porcentaje dicho como en la pantalla de comisiones: 40, o 37,5.
const pctTexto = (com, base) => {
  const x = Math.round(com * 1000 / base) / 10;
  return (Number.isInteger(x) ? x : x.toFixed(1).replace(".", ",")) + "%";
};

// Los números salen de la foto del cierre: lo que se pagó, no lo que daría hoy.
function detalleCobro(liq){
  const vh = liq.valor_hora || 0;
  const fechas = [...new Set([...liq.dias.map(d => d.fecha), ...liq.trabajos.map(t => t.fecha)])].sort();
  const dias = fechas.map(f => {
    const d = liq.dias.find(x => x.fecha === f) || {minutos: 0, tandas: []};
    const tr = liq.trabajos.filter(t => t.fecha === f).sort((a, b) => (a.numero ?? Infinity) - (b.numero ?? Infinity));
    const com = tr.reduce((a, t) => a + t.comision, 0), mt = tr.reduce((a, t) => a + t.minutos, 0);
    const pagos = Math.max(d.minutos - mt, 0), horas = redondear(pagos * vh / 60);
    const horario = d.falta ? "no vino" : d.minutos ? (d.tandas.length ? textoTandas(d.tandas).replace(/\b0(\d:)/g, "$1") : hhmm(d.minutos)) : "sin horario";
    const cuenta = d.minutos ? `<div class="cd-cuenta">${hhmm(d.minutos)} en el local${mt ? ` − ${hhmm(mt)} en trabajos` : ""} = <b>${hhmm(pagos)} por hora, ${fmt(horas)}</b></div>` : "";
    const trabajos = tr.map(t => {
      const de = t.suelto ? "sin comprobante" : `${esc(t.cliente ? titulo(t.cliente) : "mostrador")}${t.numero ? ` · #${t.numero}` : ""}`;
      return `<div class="cd-tr"><b>${esc(t.nombre)}${t.cantidad > 1 ? ` ×${t.cantidad}` : ""}</b><span class="plata">${fmt(t.comision)}</span>
        <span class="det">${de} · ${t.minutos ? hhmm(t.minutos) : "sin duración"}${t.base ? ` · ${pctTexto(t.comision, t.base)} de ${fmt(t.base)}` : ""}</span></div>`;
    }).join("");
    const cab = `<b>${diaCorto(f)}</b>
        <span class="det">${horario}${tr.length ? `<small>${plural(tr.length, "trabajo", "trabajos")}</small>` : ""}</span>
        <span class="plata">${fmt(com + horas)}</span>`;
    // Un día sin nada adentro (el que no vino) no se abre
    if(!cuenta && !trabajos) return `<div class="cd"><div class="cd-fila">${cab}<span></span></div></div>`;
    return `<div class="cd"><button type="button" class="cd-fila" aria-expanded="false">${cab}<span class="flecha">${icono("flecha")}</span></button>
      <div class="cd-cuerpo" hidden>${cuenta}${trabajos}</div></div>`;
  }).join("");

  const movs = (liq.movimientos || []).filter(m => !m.anulado);
  const suma = tipo => movs.filter(m => m.tipo === tipo).reduce((a, m) => a + m.monto, 0);
  const movHTML = movs.map(m => `<div class="cd-mov"><b>${m.tipo === "adelanto" ? "Adelanto"
        : `${esc(m.nombre)}${m.cantidad > 1 ? " ×" + m.cantidad : ""}`}</b><span class="plata">${fmt(-m.monto)}</span>
      <span class="det">${diaCorto(m.fecha)} · ${m.tipo === "adelanto" ? formaTexto(m.forma_pago)
        : `producto · de lista ${fmt((m.precio_lista || 0) * (m.cantidad || 1))}`}</span></div>`).join("");
  const nTr = liq.trabajos.length;
  const renglon = (rot, chico, monto) => `<div class="r"><span>${rot}${chico ? `<small>${chico}</small>` : ""}</span><span class="plata">${monto}</span></div>`;
  const pie = [formaTexto(liq.forma_pago), liq.egreso_numero ? `egreso #${liq.egreso_numero}` : null].filter(Boolean).join(" · ");
  return `${dias || `<p class="tenue">Sin detalle de días.</p>`}
    ${movHTML ? `<h4 class="cd-sec">Adelantos y productos</h4>${movHTML}` : ""}
    <div class="cd-tot">
      ${nTr || liq.total_comisiones ? renglon("Comisiones", `${plural(nTr, "trabajo", "trabajos")} · ${hhmm(liq.minutos_comision || 0)}`, fmt(liq.total_comisiones)) : ""}
      ${vh || liq.total_horas ? renglon("Horas", `${hhmm(liq.minutos_pagados || 0)} a ${fmt(vh)} la hora`, fmt(liq.total_horas)) : ""}
      ${liq.total_fijo ? renglon("Fijo por semana", "", fmt(liq.total_fijo)) : ""}
      ${suma("adelanto") ? renglon("Adelantos", "", fmt(-suma("adelanto"))) : ""}
      ${suma("producto") ? renglon("Productos", "", fmt(-suma("producto"))) : ""}
      <div class="r fin"><span>Cobrado${pie ? `<small>${pie}</small>` : ""}</span><span class="plata">${fmt(liq.total)}</span></div>
    </div>
    ${liq.notas ? `<p class="cd-nota">${esc(liq.notas)}</p>` : ""}
    ${liq.corregido_en ? `<p class="cd-nota">Era hasta el ${diaLargo(liq.hasta_original)}. Lo cambió ${esc(liq.corregido_por || "")} el ${dm(liq.corregido_en.slice(0, 10))}: ${esc(liq.corregido_motivo || "")}</p>` : ""}`;
}

/* ======================= los días ======================= */

const aMin = t => { const [h, m] = t.split(":").map(Number); return h*60 + m; };
const aHora = m => `${String(Math.floor(m/60)).padStart(2,"0")}:${String(m%60).padStart(2,"0")}`;
const minTandas = t => t.reduce((a, [x, y]) => a + aMin(y) - aMin(x), 0);
// Los descansos juntos: lo que hay entre que salió de una tanda y volvió a la siguiente.
const descanso = t => t.slice(1).reduce((a, x, i) => a + aMin(x[0]) - aMin(t[i][1]), 0);
const textoTandas = t => t.map(([x, y]) => `${x} a ${y}`).join(" y ");
// El horario de un día dicho en una línea; las filas de antes de las tandas solo tienen minutos.
const horarioDe = d => d.tandas.length
  ? `${textoTandas(d.tandas)}${d.tandas.length > 1 ? ` · ${hhmm(descanso(d.tandas))} de descanso` : ""}`
  : hhmm(d.minutos);
// Como el round() del backend: el medio va al par.
const redondear = x => { const f = Math.floor(x), r = x - f; return r > .5 || (r === .5 && f % 2) ? f + 1 : f; };
const ROT = DUENO ? ["Entró", "Salió", "Volvió", "Se fue"] : ["Entré", "Salí", "Volví", "Me fui"];
const TANDAS_MAX = 4;

/* Los días, del más nuevo al más viejo. El domingo y el lunes en blanco van
   juntos en un renglón: la pelu está cerrada y se abre solo si ella vino. */
function dibujarDias(dias, r){
  const quieto = d => d.cerrado && !d.minutos && !d.trabajos.length && !d.falta;
  const html = [];
  for(let i = 0; i < dias.length; i++){
    if(!quieto(dias[i])){ html.push(dibujarDia(dias[i], r)); continue; }
    const par = [dias[i]];
    while(i + 1 < dias.length && quieto(dias[i + 1]) && sumarDias(dias[i + 1].fecha, 1) === par[0].fecha)
      par.unshift(dias[++i]);
    html.push(peluCerrada(par, r));
  }
  return html.join("");
}

function peluCerrada(par, r){
  const hoy = par.some(d => d.fecha === hoyArg());
  return `<div class="dia cerrado-par${hoy ? " hoy-d" : ""}"><div class="dia-fila quieta">
    <b>${par.map(d => diaCorto(d.fecha)).join(" y ")}</b><span class="det"><span class="tenue">Pelu cerrada</span></span>
    <span class="vine">${par.map(d => `<button class="b-out btn-chico cargar-h" data-emp="${r.empleado.id}" data-fecha="${d.fecha}">${
      DUENO ? "Vino" : "Vine"} el ${diaDe(d.fecha).toLowerCase()}</button>`).join("")}</span></div></div>`;
}

/* Un renglón por día, que se abre para ver el horario y los trabajos. Están
   todos los días desde el último pago, así que uno en blanco es "no vino" y no
   "falta cargarlo". */
function dibujarDia(d, r){
  const emp = r.empleado.id, esHoy = d.fecha === hoyArg();
  const rotulo = esHoy ? `Hoy ${dm(d.fecha)}` : diaCorto(d.fecha);
  const clase = `dia${esHoy ? " hoy-d" : ""}`;
  const botonHorario = txt => d.horas_pagadas ? ""
    : `<button class="b-out btn-chico cargar-h" data-emp="${emp}" data-fecha="${d.fecha}">${txt}</button>`;
  if(d.falta) return `<div class="${clase} falta-d"><div class="dia-fila quieta">
    <b>${rotulo}</b><span class="det"><span class="falto">${DUENO ? "No vino" : "No viniste"}</span></span>
    <span class="vine"><button class="b-out btn-chico deshacer-falta" data-emp="${emp}" data-fecha="${d.fecha}">Deshacer</button></span></div></div>`;
  if(!d.minutos && !d.trabajos.length) return `<div class="${clase}"><div class="dia-fila quieta">
    <b>${rotulo}</b><span class="det"><span class="tenue">${d.horas_pagadas ? "horas ya cobradas"
      : esHoy ? "todavía sin cargar" : "sin cargar"}</span></span>
    ${d.horas_pagadas ? "" : `<span class="vine">${botonHorario("Cargar horario")}
      <button class="b-out btn-chico marcar-falta" data-emp="${emp}" data-fecha="${d.fecha}">${DUENO ? "No vino" : "No vine"}</button></span>`}</div></div>`;

  const faltaHoras = !d.minutos && !d.horas_pagadas && !d.cerrado;
  const faltaTiempo = d.trabajos.some(t => !t.minutos);
  const det = (d.horas_pagadas ? "horas ya cobradas" : faltaHoras ? `<span class="falta">Falta el horario</span>`
               : !d.minutos ? `<span class="tenue">Pelu cerrada</span>`
               : d.tandas.length ? textoTandas(d.tandas) : hhmm(d.minutos))
    + ` · ${d.trabajos.length ? plural(d.trabajos.length, "trabajo", "trabajos") : "sin trabajos"}`
    + (faltaTiempo ? ` · <span class="falta">falta un tiempo</span>` : "")
    + (DUENO && d.sin_respaldo ? ` <span class="sin-comp">sin trabajos</span>` : "");
  const k = `dia${emp}-${d.fecha}`, abierto = ABIERTOS.has(k);
  return `<div class="${clase}${abierto ? " abierto" : ""}">
    <button class="dia-fila" data-k="${k}" aria-expanded="${abierto}"><b>${rotulo}</b><span class="det">${det}</span>
      <span class="plata">${fmt(d.total)}</span><span class="flecha">${icono("flecha")}</span></button>
    ${abierto ? `<div class="dia-cuerpo">
      <div class="dia-horario">${d.horas_pagadas ? `<span>Las horas de este día ya se cobraron.</span>`
        : d.minutos ? `<span><b>${horarioDe(d)}</b></span>${botonHorario("Corregir horario")}`
        : d.cerrado ? `<span class="tenue">Pelu cerrada: se paga la comisión sola</span>${botonHorario("Cargar horario")}`
        : `<span class="falta">Sin horario</span>${botonHorario("Cargar horario")}`}</div>
      ${d.minutos ? `<div class="cuentita">${hhmm(d.minutos)} en el local${d.minutos_trabajos ? ` − ${hhmm(d.minutos_trabajos)} en trabajos con comisión` : ""} = <b>${hhmm(d.minutos_pagados)} por hora</b>, ${fmt(d.horas)}</div>` : ""}
      ${d.trabajos.map(t => dibujarTrabajo(t, emp)).join("")}
      <div class="dia-acciones"><button class="b-out btn-chico agregar-trabajo" data-emp="${emp}" data-fecha="${d.fecha}">+ Trabajo sin comprobante</button></div>
    </div>` : ""}
  </div>`;
}

function dibujarTrabajo(t, emp){
  const marca = t.suelto
    ? `<span class="sin-comp">sin comprobante</span>`
    : (t.cliente_id
        ? `<a class="ver-comp" href="/cuenta?id=${t.cliente_id}&comp=${t.comprobante_id}">#${t.numero}</a>`
        : `<span class="tenue">#${t.numero}</span>`);
  const quien = t.suelto ? "" : (t.cliente ? titulo(t.cliente) : "mostrador") + " · ";
  const clave = t.suelto ? `data-trabajo="${t.id}"` : `data-linea="${t.linea_id}"`;
  return `<div class="trab${t.minutos ? "" : " sin-tiempo"}">
    <div><b>${esc(t.nombre)}${t.cantidad>1?` ×${t.cantidad}`:""} ${marca}</b>
      <span class="det">${esc(quien)}${fmt(t.base)} · ${t.pct ?? 0}%${
        t.suelto ? ` · <a href="#" class="borrar-suelto" data-emp="${emp}" data-trabajo="${t.id}">borrar</a>` : ""}</span></div>
    <span class="dur">${t.minutos ? hhmm(t.minutos) : `<span class="falta">falta el tiempo</span>`}
      <button class="editar-min" data-emp="${emp}" ${clave} aria-label="Cambiar cuánto duró">${icono("lapiz")}</button></span>
    <span class="plata${t.minutos ? "" : " no-cuenta"}">${fmt(t.comision)}</span>
  </div>`;
}

// Los adelantos y productos que se van a descontar. Anular es de hoy para ella y de cualquier día para la dueña.
function movsHTML(r){
  return r.movimientos.map(m => `<div class="mov"><div>
      <b>${m.tipo === "adelanto" ? "Adelanto" : `${esc(m.nombre)}${m.cantidad > 1 ? " ×" + m.cantidad : ""}`}</b>
      <span class="det">${diaCorto(m.fecha)} · ${m.tipo === "adelanto"
        ? (m.forma_pago === "Mixto" ? `${fmt(m.efectivo)} en efectivo y ${fmt(m.monto - m.efectivo)} por transferencia` : formaTexto(m.forma_pago))
        : `se descuenta · de lista ${fmt(m.precio_lista * m.cantidad)}`}</span></div>
      ${DUENO || m.fecha === hoyArg() ? `<button class="b-del anular-mov" data-emp="${r.empleado.id}" data-id="${m.id}">Anular</button>` : "<span></span>"}
      <span class="plata">${fmt(-m.monto)}</span></div>`).join("");
}

/* ---------- el horario, en tandas ---------- */

function tandasHTML(t){
  t = t && t.length ? t : [["", ""]];
  const n = t.length;
  return t.map(([a, b], i) => `<div class="tanda">
      <div><label>${ROT[i ? 2 : 0]}</label><input type="time" class="ta" value="${a}"></div>
      <div><label>${ROT[n > 1 && i === n - 1 ? 3 : 1]}</label><input type="time" class="tb" value="${b}"></div>
      ${i && i === n - 1 ? `<button type="button" class="quitar" aria-label="Sacar la última tanda">${icono("cruz")}</button>` : ""}</div>`).join("")
    + (n < TANDAS_MAX ? `<button type="button" class="mas-tanda">+ ${DUENO ? "Volvió" : "Volví"} después de un descanso</button>` : "")
    + `<div class="tandas-pie"><span class="suma"></span><span class="desc"></span></div>`;
}
function leerTandas(caja){
  return [...caja.querySelectorAll(".tanda")].map(x => [x.querySelector(".ta").value || "", x.querySelector(".tb").value || ""]);
}
function tandasValidas(t){
  if(t.some(([a, b]) => !a || !b || aMin(b) <= aMin(a))) return false;
  return t.every((x, i) => !i || aMin(x[0]) >= aMin(t[i - 1][1]));
}
/* Engancha un editor ya dibujado. `boton` es el que guarda: dice cuántas horas
   va a guardar, y no se puede tocar mientras el horario no cierra. */
function engancharTandas(caja, boton){
  const act = () => {
    const t = leerTandas(caja), ok = tandasValidas(t);
    caja.querySelector(".suma").textContent = ok ? "= " + hhmm(minTandas(t)) : "";
    caja.querySelector(".desc").textContent = ok && t.length > 1 ? `${hhmm(descanso(t))} de descanso` : "";
    boton.disabled = !ok;
    boton.textContent = ok ? `Guardar ${hhmm(minTandas(t))}` : "Guardar";
  };
  caja.querySelectorAll("input").forEach(i => i.oninput = act);
  const redibujar = t => { caja.innerHTML = tandasHTML(t); engancharTandas(caja, boton); };
  const mas = caja.querySelector(".mas-tanda"), quitar = caja.querySelector(".quitar");
  if(mas) mas.onclick = () => {
    const t = leerTandas(caja), fin = t[t.length - 1][1];
    t.push([fin ? aHora(Math.min(aMin(fin) + 60, 23*60)) : "", ""]);
    redibujar(t);
  };
  if(quitar) quitar.onclick = () => redibujar(leerTandas(caja).slice(0, -1));
  act();
}

const guardarHorario = (emp, fecha, tandas) => mandar("/api/sueldos/horas", "PUT",
  {empleado_id: emp, fecha, tandas: tandas.map(([desde, hasta]) => ({desde, hasta}))});

let EDITANDO_HOY = false;
function tarjetaHoy(d){
  if(d.falta) return `<div class="hoy"><div class="hoy-cab"><h3>Hoy, ${diaLargo(d.fecha)}</h3></div>
    <div class="cargado"><span>Hoy no viniste</span><button class="b-out deshacer-falta" data-emp="${YO}" data-fecha="${d.fecha}">Deshacer</button></div></div>`;
  if(d.minutos && !EDITANDO_HOY) return `<div class="hoy"><div class="hoy-cab"><h3>Hoy, ${diaLargo(d.fecha)}</h3></div>
    <div class="cargado"><span>${d.tandas.length ? horarioDe(d) : "Horas cargadas"}</span><b>${hhmm(d.minutos)}</b>
      <button class="lapiz" id="editarHoy" aria-label="Corregir el horario de hoy">${icono("lapiz")}</button></div></div>`;
  if(d.cerrado && !d.minutos && !EDITANDO_HOY) return `<div class="hoy"><div class="hoy-cab"><h3>Hoy, ${diaLargo(d.fecha)}</h3></div>
    <div class="cargado"><span>Pelu cerrada</span><button class="b-out" id="vineHoy">Vine igual</button></div></div>`;
  return `<div class="hoy"><div class="hoy-cab"><h3>Hoy, ${diaLargo(d.fecha)}</h3></div>
    <div class="tandas" id="hoyTandas" data-fecha="${d.fecha}">${tandasHTML(d.tandas)}</div>
    <div class="hoy-acc">${!d.trabajos.length && !d.cerrado ? `<button class="b-out marcar-falta hoy-falta" data-emp="${YO}" data-fecha="${d.fecha}">Hoy no vine</button>` : ""}
      ${EDITANDO_HOY ? `<button class="b-out" id="cancelarHoy">Cancelar</button>` : ""}
      <button class="b-ok" id="guardarHoy">Guardar</button></div></div>`;
}

/* Un cartel propio y no preguntar(): adentro va un formulario, no un texto. Usa
   las mismas piezas, así se ve igual que los demás carteles de la app. */
function cartelForm({ titulo, texto = "", cuerpo, si = "Guardar", extra = null, clase = "", alAbrir, alSi }){
  const fondo = document.createElement("div");
  fondo.className = "dlg-fondo";
  fondo.innerHTML = `<div class="dlg ${clase}" role="dialog" aria-modal="true" aria-labelledby="dlgTitulo">
    <h3 id="dlgTitulo">${esc(titulo)}</h3>${texto ? `<p class="dlg-p">${esc(texto)}</p>` : ""}
    <div class="dlg-cuerpo">${cuerpo}</div>
    <div class="dlg-acciones">${extra ? `<button type="button" class="b-out dlg-extra">${esc(extra.texto)}</button>` : ""}
      <button type="button" class="b-out dlg-no">Cancelar</button>
      <button type="button" class="dlg-si">${esc(si)}</button></div></div>`;
  document.body.appendChild(fondo);
  const cerrar = () => { fondo.remove(); removeEventListener("keydown", tecla, true); };
  const tecla = e => { if(e.key === "Escape"){ e.preventDefault(); cerrar(); } };
  addEventListener("keydown", tecla, true);
  fondo.onclick = e => { if(e.target === fondo) cerrar(); };
  fondo.querySelector(".dlg-no").onclick = cerrar;
  const bSi = fondo.querySelector(".dlg-si");
  bSi.onclick = async () => {
    bSi.disabled = true;
    if(await alSi(fondo) !== false) cerrar(); else bSi.disabled = false;
  };
  if(extra) fondo.querySelector(".dlg-extra").onclick = async () => { cerrar(); await extra.alClick(); };
  if(alAbrir) alAbrir(fondo, bSi);
  (fondo.querySelector("input:not([type=date])") || bSi).focus();
}

const diaDeResumen = (emp, fecha) => (RES[emp]?.dias || []).find(x => x.fecha === fecha);

function cartelHorario(emp, fecha){
  const d = diaDeResumen(emp, fecha);
  if(!d) return;
  cartelForm({
    titulo: `Horario del ${diaLargo(fecha)}`, texto: DUENO ? RES[emp].empleado.nombre : "",
    cuerpo: `<div class="tandas caja-t">${tandasHTML(d.tandas)}</div>`,
    extra: d.trabajos.length ? null : { texto: DUENO ? "No vino" : "No vine",
      alClick: () => mandar("/api/sueldos/horas", "PUT", {empleado_id: emp, fecha, tandas: [], falta: !d.cerrado}) },
    alAbrir: (fondo, bSi) => engancharTandas(fondo.querySelector(".caja-t"), bSi),
    alSi: async fondo => {
      const t = leerTandas(fondo.querySelector(".caja-t"));
      if(!tandasValidas(t)) return false;
      return await guardarHorario(emp, fecha, t);
    }});
}

function cartelDuracion(emp, t){
  const actual = t.minutos || 0;
  cartelForm({
    titulo: `¿Cuánto duró ${t.nombre}?`,
    texto: t.duracion_catalogo ? `En el catálogo decía ${hhmm(t.duracion_catalogo)}.` : "",
    cuerpo: `<div class="dos-campos">
      <div><label for="durH">Horas</label><input id="durH" type="number" inputmode="numeric" min="0" max="12" value="${Math.floor(actual/60) || ""}"></div>
      <div><label for="durM">Minutos</label><input id="durM" type="number" inputmode="numeric" min="0" max="59" step="5" value="${actual % 60 || ""}"></div></div>`,
    extra: t.minutos_propios && t.duracion_catalogo
      ? { texto: "La del catálogo", alClick: () => guardarDuracion(emp, t, 0) } : null,
    alSi: async fondo => {
      const m = (parseInt(fondo.querySelector("#durH").value, 10) || 0) * 60
              + (parseInt(fondo.querySelector("#durM").value, 10) || 0);
      if(m <= 0){ toast("Poné cuánto duró"); return false; }
      return await guardarDuracion(emp, t, m);
    }});
}
// Cero la deja sin cargar, o con la del catálogo si el trabajo es de antes de cargarla a mano.
const guardarDuracion = (emp, t, minutos) => mandar("/api/sueldos/trabajo-minutos", "PUT", t.suelto
  ? {empleado_id: emp, trabajo_id: t.id, minutos}
  : {empleado_id: emp, linea_id: t.linea_id, minutos});

/* ---------- las formas de pago: efectivo, transferencia o mixto ---------- */

function formasHTML(id, forma){
  return `<div class="fichas" data-formas="${id}">${["Efectivo","Transferencia","Mixto"].map(x =>
      `<button type="button" class="ficha${x === forma ? " on" : ""}" data-f="${x}">${x}</button>`).join("")}</div>
    <div class="mixto" data-mixto="${id}" ${forma === "Mixto" ? "" : "hidden"}>
      <label for="ef${id}">En efectivo</label><input id="ef${id}" inputmode="numeric" placeholder="$0"><span class="resto"></span></div>`;
}
// Engancha las fichas y devuelve el estado vivo: {forma, ef}.
function engancharFormas(raiz, id, total, alCambiar){
  const st = { forma: raiz.querySelector(`[data-formas="${id}"] .ficha.on`).dataset.f, ef: 0 };
  const mix = raiz.querySelector(`[data-mixto="${id}"]`), inp = mix.querySelector("input");
  const act = () => {
    const t = total();
    st.ef = Math.min(pesos(inp.value), t);
    inp.value = st.ef ? fmt(st.ef) : "";
    mix.querySelector(".resto").textContent = st.ef ? `y ${fmt(t - st.ef)} por transferencia` : "";
    alCambiar(st);
  };
  raiz.querySelectorAll(`[data-formas="${id}"] .ficha`).forEach(b => b.onclick = () => {
    st.forma = b.dataset.f;
    raiz.querySelectorAll(`[data-formas="${id}"] .ficha`).forEach(x => x.classList.toggle("on", x === b));
    mix.hidden = st.forma !== "Mixto";
    if(!mix.hidden) setTimeout(() => inp.focus(), 20);
    act();
  });
  inp.oninput = act;
  act();
  return st;
}
const formaLista = (st, t) => st.forma !== "Mixto" || (st.ef > 0 && st.ef < t);

/* ---------- adelanto y producto ---------- */

function cartelAdelanto(emp){
  let st, clave = claveDeCobro();
  const nombre = RES[emp].empleado.nombre;
  cartelForm({ titulo: DUENO ? `Adelanto a ${nombre}` : "Adelanto", si: "Dar el adelanto",
    texto: `Sale de la caja de hoy y se descuenta del próximo pago.`,
    cuerpo: `<div class="campo"><label for="adMonto">Cuánto</label><input id="adMonto" class="monto-grande" inputmode="numeric" placeholder="$0"></div>
      <div class="campo"><label>${DUENO ? "Cómo se lo lleva" : "Cómo te lo llevás"}</label>${formasHTML("ad", "Efectivo")}</div>`,
    alAbrir: (f, si) => {
      const inp = f.querySelector("#adMonto");
      const leyenda = () => {
        const n = pesos(inp.value);
        si.disabled = !n || !formaLista(st, n);
        si.textContent = !n ? "Dar el adelanto" : st.forma === "Mixto" ? `Adelanto de ${fmt(n)}` : `Adelanto de ${fmt(n)} en ${st.forma.toLowerCase()}`;
      };
      st = engancharFormas(f, "ad", () => pesos(inp.value), () => st && leyenda());
      inp.oninput = () => { const n = pesos(inp.value); inp.value = n ? fmt(n) : ""; f.querySelector("#efad").dispatchEvent(new Event("input")); leyenda(); };
      leyenda();
    },
    alSi: async f => {
      const n = pesos(f.querySelector("#adMonto").value);
      if(!n || !formaLista(st, n)) return false;
      const ok = await mandar("/api/sueldos/adelanto", "POST", {empleado_id: emp, monto: n, forma_pago: st.forma,
        efectivo: st.forma === "Mixto" ? st.ef : null, clave});
      if(ok) toast(`Adelanto de ${fmt(n)} anotado en la caja de hoy`);
      return ok;
    }});
}

/* Un producto que se lleva: se descuenta del próximo pago o se paga ahora, y
   ahí es un ticket a su nombre como cualquier otro. El precio lo pone ella; al
   lado queda el de la lista, que es lo que mira la dueña antes de pagar. */
async function cartelProducto(emp){
  const productos = await (await pedir("/api/sueldos/productos")).json();
  let prod = null, cant = 1, como = "descuento";
  const clave = claveDeCobro(), nombre = RES[emp].empleado.nombre;
  cartelForm({ titulo: DUENO ? `${nombre} se lleva un producto` : "Me llevo un producto", clase: "ancho",
    si: "Elegí un producto", cuerpo: `<div id="prodZona"></div>`,
    alAbrir: (f, si) => {
      const zona = f.querySelector("#prodZona");
      const dibujar = () => {
        if(!prod){
          zona.innerHTML = `<input id="pBusca" placeholder="Buscar en el inventario">
            <div class="prod-lista">${productos.map(p => `<button type="button" class="prod" data-id="${p.id}"${p.stock != null && p.stock <= 0 ? " disabled" : ""}>
              <span><b>${esc(p.nombre)}</b><span class="det">${p.stock != null ? ` · quedan ${p.stock}` : ""}</span></span>
              <span class="plata">${fmt(p.precio)}</span></button>`).join("") || `<div class="vacio-chico">No hay productos en el inventario.</div>`}</div>`;
          const b = zona.querySelector("#pBusca");
          b.oninput = () => zona.querySelectorAll(".prod").forEach(x =>
            x.hidden = !sinAcentos(x.querySelector("b").textContent).includes(sinAcentos(b.value)));
          zona.querySelectorAll(".prod").forEach(x => x.onclick = () => {
            prod = productos.find(p => String(p.id) === x.dataset.id); cant = 1; dibujar();
          });
          si.disabled = true; si.textContent = "Elegí un producto";
          setTimeout(() => b.focus(), 30);
          return;
        }
        zona.innerHTML = `<div class="prod-elegido"><span><b>${esc(prod.nombre)}</b>${prod.stock != null ? `<span class="tenue"> · quedan ${prod.stock}</span>` : ""}</span>
            <button type="button" id="pOtro">Cambiar</button></div>
          <div class="dos">
            <div class="campo"><label>Cantidad</label><div class="paso"><button type="button" id="pMenos" aria-label="Uno menos">−</button>
              <span id="pCant">${cant}</span><button type="button" id="pMas" aria-label="Uno más">+</button></div></div>
            <div class="campo"><label for="pPrecio">${DUENO ? "Lo que paga" : "Lo que pagás"} por cada uno</label>
              <input id="pPrecio" inputmode="numeric" value="${fmt(prod.precio)}">
              <span class="lista-precio">En la lista sale ${fmt(prod.precio)}</span></div>
          </div>
          <div class="campo"><label>${DUENO ? "Cómo lo paga" : "Cómo lo pagás"}</label><div class="fichas">
            <button type="button" class="ficha${como === "descuento" ? " on" : ""}" data-c="descuento">Que se descuente</button>
            <button type="button" class="ficha${como === "efectivo" ? " on" : ""}" data-c="efectivo">Ahora, en efectivo</button>
            <button type="button" class="ficha${como === "transfer" ? " on" : ""}" data-c="transfer">Ahora, transferencia</button></div></div>`;
        const precio = zona.querySelector("#pPrecio");
        const act = () => {
          const t = pesos(precio.value) * cant;
          // Sin cargo es solo descontado: pagado ahora sería un ticket de $0.
          si.disabled = !t && como !== "descuento";
          si.textContent = como === "descuento" ? (t ? `Descontar ${fmt(t)}` : "Llevarlo sin cargo")
                                                : `Cobrar ${fmt(t)} en ${como === "efectivo" ? "efectivo" : "transferencia"}`;
        };
        precio.oninput = () => { precio.value = fmt(pesos(precio.value)); act(); };
        zona.querySelector("#pOtro").onclick = () => { prod = null; dibujar(); };
        const tope = prod.stock != null ? Math.max(prod.stock, 1) : 99;
        zona.querySelector("#pMenos").onclick = () => { cant = Math.max(1, cant - 1); zona.querySelector("#pCant").textContent = cant; act(); };
        zona.querySelector("#pMas").onclick = () => { cant = Math.min(tope, cant + 1); zona.querySelector("#pCant").textContent = cant; act(); };
        zona.querySelectorAll(".fichas .ficha").forEach(b => b.onclick = () => {
          como = b.dataset.c; zona.querySelectorAll(".fichas .ficha").forEach(x => x.classList.toggle("on", x === b)); act();
        });
        act();
      };
      dibujar();
    },
    alSi: async f => {
      if(!prod) return false;
      const precio = pesos(f.querySelector("#pPrecio").value);
      if(como === "descuento"){
        const ok = await mandar("/api/sueldos/producto", "POST",
          {empleado_id: emp, item_id: prod.id, cantidad: cant, precio, clave});
        if(ok) toast("Anotado: se descuenta del próximo pago");
        return ok;
      }
      // Pagado ahora es una venta: el ajuste por unidad lleva la lista de esa
      // forma de pago al precio que se dijo, igual en las dos listas.
      const lista = como === "efectivo" ? prod.precio : prod.precio_transfer;
      const ajuste = precio - lista;
      const r = await pedir("/api/comprobantes", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ tipo: "ticket", cliente_nombre: nombre, forma_pago: como, cobrar: true, clave,
          lineas: [{ item_id: prod.id, cantidad: cant, ajuste_monto: ajuste,
                     ajuste_nombre: ajuste ? "Precio empleada" : null }] })});
      if(!r.ok){ toast((await r.json().catch(() => ({}))).detail || "No se pudo cobrar"); return false; }
      const c = await r.json();
      toast(`Ticket N-${String(c.numero).padStart(5, "0")} a nombre de ${nombre}`);
      await refrescar();
    }});
}

/* ---------- enganchar ---------- */

function enganchar(raiz){
  raiz.querySelectorAll(".dia-fila[data-k]").forEach(b => b.onclick = () => {
    const k = b.dataset.k; ABIERTOS.has(k) ? ABIERTOS.delete(k) : ABIERTOS.add(k); repintar();
  });
  raiz.querySelectorAll(".cargar-h").forEach(b => b.onclick = ev => {
    ev.stopPropagation(); cartelHorario(Number(b.dataset.emp), b.dataset.fecha);
  });
  // Marcar que no vino, o deshacerlo: el día vuelve a quedar sin cargar.
  raiz.querySelectorAll(".marcar-falta, .deshacer-falta").forEach(b => b.onclick = ev => {
    ev.stopPropagation();
    const falta = b.classList.contains("marcar-falta");
    mandar("/api/sueldos/horas", "PUT", {empleado_id: Number(b.dataset.emp), fecha: b.dataset.fecha, tandas: [], falta});
  });
  const caja = raiz.querySelector("#hoyTandas");
  if(caja){
    const boton = $("#guardarHoy");
    engancharTandas(caja, boton);
    boton.onclick = async () => {
      const t = leerTandas(caja);
      if(!tandasValidas(t)) return;
      boton.disabled = true;
      EDITANDO_HOY = false;
      if(await guardarHorario(YO, caja.dataset.fecha, t)) toast("Horario de hoy guardado");
      else { EDITANDO_HOY = true; boton.disabled = false; }
    };
  }
  const editarHoy = raiz.querySelector("#editarHoy") || raiz.querySelector("#vineHoy"),
        cancelarHoy = raiz.querySelector("#cancelarHoy");
  if(editarHoy) editarHoy.onclick = () => { EDITANDO_HOY = true; repintar(); };
  if(cancelarHoy) cancelarHoy.onclick = () => { EDITANDO_HOY = false; repintar(); };
  raiz.querySelectorAll(".editar-min").forEach(b => b.onclick = () => {
    const emp = Number(b.dataset.emp);
    const t = RES[emp].dias.flatMap(d => d.trabajos).find(x => b.dataset.linea
      ? String(x.linea_id) === b.dataset.linea : x.suelto && String(x.id) === b.dataset.trabajo);
    if(t) cartelDuracion(emp, t);
  });
  raiz.querySelectorAll(".agregar-trabajo").forEach(b => b.onclick = () => abrirFormTrabajo(b));
  raiz.querySelectorAll(".borrar-suelto").forEach(a => a.onclick = async e => {
    e.preventDefault();
    if(!await confirmar("¿Borrar este trabajo cargado a mano?", { si: "Borrar", peligro: true })) return;
    await mandar("/api/sueldos/trabajo-suelto/" + a.dataset.trabajo, "DELETE");
  });
  raiz.querySelectorAll(".dar-adelanto").forEach(b => b.onclick = () => cartelAdelanto(Number(b.dataset.emp)));
  raiz.querySelectorAll(".dar-producto").forEach(b => b.onclick = () => cartelProducto(Number(b.dataset.emp)));
  raiz.querySelectorAll(".anular-mov").forEach(b => b.onclick = async () => {
    const m = RES[b.dataset.emp].movimientos.find(x => String(x.id) === b.dataset.id);
    const motivo = await pedirMotivo(`¿Anular ${m.tipo === "adelanto" ? `el adelanto de ${fmt(m.monto)}` : m.nombre}?\n\n${
      m.tipo === "adelanto" ? "La plata vuelve a la caja" : "Vuelve al stock"} y deja de descontarse.`);
    if(!motivo) return;
    if(await mandar(`/api/sueldos/movimientos/${m.id}?motivo=${encodeURIComponent(motivo)}`, "DELETE"))
      toast("Anulado");
  });
}

const repintar = () => DUENO ? pintarDuena() : pintarEmpleada();

/* El formulario de un trabajo sin comprobante aparece recién cuando se lo pide,
   pegado al día que lo va a recibir. */
function abrirFormTrabajo(boton){
  document.querySelectorAll(".form-trabajo").forEach(x => x.remove());
  if(!ITEMS.length){ toast("Falta poner en el catálogo cuáles van a comisión"); return; }
  const fecha = boton.dataset.fecha, emp = Number(boton.dataset.emp);
  const caja = document.createElement("div");
  caja.className = "agregar form-trabajo";
  caja.innerHTML = `
    <div class="ancho"><label>Trabajo del ${dm(fecha)}</label>
      <select class="fItem">${ITEMS.map(i=>`<option value="${i.id}">${esc(i.nombre)} — ${fmt(i.precio)}</option>`).join("")}</select></div>
    <div style="flex:0 0 80px;"><label>Cant.</label>
      <input type="number" class="fCant" min="1" value="1" inputmode="numeric"></div>
    <div style="flex:0 0 90px;"><label>Horas</label>
      <input type="number" class="fHoras" min="0" max="24" inputmode="numeric" placeholder="1"></div>
    <div style="flex:0 0 90px;"><label>Min</label>
      <input type="number" class="fMin" min="0" max="59" step="5" inputmode="numeric" placeholder="30"></div>
    <button class="b-ok fOk">Agregar</button>
    <button class="b-out fNo">Cancelar</button>`;
  boton.after(caja);
  const sel = caja.querySelector(".fItem");
  caja.querySelector(".fNo").onclick = () => caja.remove();
  caja.querySelector(".fOk").onclick = async () => {
    const minutos = (parseInt(caja.querySelector(".fHoras").value,10)||0)*60
                  + (parseInt(caja.querySelector(".fMin").value,10)||0);
    if(minutos <= 0){ toast("Poné cuánto duró el trabajo"); return; }
    await mandar("/api/sueldos/trabajo-suelto", "POST", {
      empleado_id: emp, item_id: Number(sel.value),
      cantidad: Math.max(1, parseInt(caja.querySelector(".fCant").value,10)||1),
      fecha, minutos});
  };
  sel.focus();
}

/* Un solo lugar donde se habla con el servidor: si algo falla se muestra el
   motivo que mandó el backend en vez de dejar la pantalla como si hubiera
   guardado. Después de cualquier cambio se recarga todo. */
async function mandar(url, metodo, cuerpo){
  try{
    const r = await pedir(url, {
      method: metodo,
      headers: cuerpo ? {"Content-Type":"application/json"} : {},
      body: cuerpo ? JSON.stringify(cuerpo) : undefined});
    if(!r.ok){
      const e = await r.json().catch(()=>({}));
      toast(e.detail || "No se pudo guardar");
      return false;
    }
    await refrescar();
    return true;
  }catch(e){
    toast("No se pudo guardar: " + e.message);
    return false;
  }
}

/* ---------- cerrar la puerta sola ---------- */

/* La tablet pasa de mano en mano, así que la pantalla se cierra sola: cuando
   deja de estar a la vista, cuando pasan unos minutos sin que nadie la toque y
   cuando el servidor dice que el permiso ya no vale. Cerrar es tirar el permiso
   Y esconder lo dibujado, o los números siguen en pantalla. */
const MINUTOS_QUIETA = 3;
let relojQuieta = null;

function cerrarPuerta(motivo){
  if(DUENO || !PERMISO) return;
  PERMISO = null; YO = null;
  clearTimeout(relojQuieta);
  $("#todo").hidden = true;
  abrirPuerta(motivo);
}

function reiniciarRelojQuieta(){
  if(DUENO || !PERMISO) return;
  clearTimeout(relojQuieta);
  relojQuieta = setTimeout(() => cerrarPuerta("Se cerró sola por seguridad. Poné tu código de nuevo."),
                           MINUTOS_QUIETA * 60 * 1000);
}

function vigilarPantalla(){
  if(DUENO) return;
  // visibilitychange cubre cambiar de app, de pestaña y bloquear la tablet.
  document.addEventListener("visibilitychange", () => {
    if(document.hidden) cerrarPuerta("Saliste de la pantalla. Poné tu código de nuevo.");
  });
  // Y el reloj de inactividad, que se reinicia con cualquier cosa que se toque.
  ["pointerdown","keydown","input","touchstart"].forEach(ev =>
    document.addEventListener(ev, reiniciarRelojQuieta, {passive:true}));
}

/* ---------- la puerta ---------- */

/* Con el usuario empleado no se muestra nada hasta que alguien toca su nombre y
   pone su código, y se pide en CADA entrada. La que todavía no tiene código lo
   elige ahí, dos veces: la dueña no maneja códigos, solo los ve. */
let PUERTA = { paso: "nombres" };

async function abrirPuerta(motivo){
  $("#todo").hidden = true;
  $("#puerta").hidden = false;
  PUERTA = { paso: "nombres", motivo };
  let emps = [];
  try{ emps = (await (await authFetch("/api/empleados")).json()).filter(e => e.cobra_sueldo); }
  catch(e){ emps = []; }
  PUERTA.emps = emps;
  pintarPuerta();
}

function pintarPuerta(){
  const cuerpo = $("#puertaCuerpo"), ayuda = $("#puertaAyuda");
  if(PUERTA.paso === "nombres"){
    $("#puerta h2").hidden = false;
    ayuda.textContent = PUERTA.motivo || "";
    ayuda.hidden = !PUERTA.motivo;
    cuerpo.innerHTML = PUERTA.emps.length
      ? `<div class="puerta-caja"><div class="nombres">${PUERTA.emps.map(e => `
          <button class="nombre-tile" data-id="${e.id}"><span class="inicial">${esc(e.nombre[0] || "?")}</span>
            ${esc(e.nombre)}${e.tiene_pin ? "" : "<small>elegí tu código</small>"}</button>`).join("")}</div></div>`
      : `<div class="vacio"><b>No hay nadie que cobre sueldo</b>
          La dueña lo marca en Sueldos, en Valores y comisiones.</div>`;
    cuerpo.querySelectorAll(".nombre-tile").forEach(b => b.onclick = () => {
      const e = PUERTA.emps.find(x => String(x.id) === b.dataset.id);
      PUERTA = { ...PUERTA, paso: e.tiene_pin ? "pin" : "nuevo", emp: e, val: "", primero: null, error: "" };
      pintarPuerta();
    });
    return;
  }
  ayuda.hidden = true;
  $("#puerta h2").hidden = true;
  const e = PUERTA.emp, nuevo = PUERTA.paso === "nuevo";
  const titulo = !nuevo ? `Hola, ${esc(e.nombre)}` : PUERTA.primero == null ? `${esc(e.nombre)}, elegí tu código` : "Repetilo";
  const texto = !nuevo ? "Poné tu código" : PUERTA.primero == null ? "De 4 a 8 números" : "Para estar seguras de que quedó bien";
  const largo = Math.max(4, PUERTA.val.length);
  cuerpo.innerHTML = `<div class="puerta-caja"><div class="pin-caja">
    <button class="volver">‹ No soy ${esc(e.nombre)}</button>
    <h3>${titulo}</h3><p>${texto}</p>
    <div class="puntos${PUERTA.error ? " mal" : ""}">${Array.from({length: largo}, (_, i) =>
      `<i class="${i < PUERTA.val.length ? "lleno" : ""}"></i>`).join("")}</div>
    <p class="pin-error">${esc(PUERTA.error || "")}</p>
    <div class="teclado">${[1,2,3,4,5,6,7,8,9].map(n => `<button data-k="${n}">${n}</button>`).join("")}
      <button class="chico" data-k="b" aria-label="Borrar">${icono("cruz")}</button><button data-k="0">0</button>
      <button class="ok" data-k="ok">Entrar</button></div></div></div>`;
  cuerpo.querySelector(".volver").onclick = () => { PUERTA = { ...PUERTA, paso: "nombres", motivo: "" }; pintarPuerta(); };
  cuerpo.querySelectorAll(".teclado button").forEach(b => b.onclick = () => tecla(b.dataset.k));
}

// El teclado físico también sirve: en la tablet con teclado se tipea.
document.addEventListener("keydown", ev => {
  if($("#puerta").hidden || PUERTA.paso === "nombres") return;
  if(/^[0-9]$/.test(ev.key)) tecla(ev.key);
  else if(ev.key === "Backspace") tecla("b");
  else if(ev.key === "Enter") tecla("ok");
});

async function tecla(k){
  PUERTA.error = "";
  if(k === "b"){ PUERTA.val = PUERTA.val.slice(0, -1); return pintarPuerta(); }
  if(k !== "ok"){ if(PUERTA.val.length < 8) PUERTA.val += k; return pintarPuerta(); }
  if(PUERTA.val.length < 4){ PUERTA.error = "Son al menos 4 números"; return pintarPuerta(); }
  if(PUERTA.paso === "nuevo" && PUERTA.primero == null){
    PUERTA.primero = PUERTA.val; PUERTA.val = ""; return pintarPuerta();
  }
  if(PUERTA.paso === "nuevo" && PUERTA.primero !== PUERTA.val){
    PUERTA.error = "No coinciden. Empezá de nuevo"; PUERTA.primero = null; PUERTA.val = ""; return pintarPuerta();
  }
  const url = PUERTA.paso === "nuevo" ? "/api/sueldos/elegir-codigo" : "/api/sueldos/entrar";
  const r = await authFetch(url, {method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify({empleado_id: PUERTA.emp.id, pin: PUERTA.val})});
  if(!r.ok){
    PUERTA.error = (await r.json().catch(()=>({}))).detail || "No se pudo entrar";
    PUERTA.val = ""; PUERTA.primero = null;
    return pintarPuerta();
  }
  entrarCon(await r.json());
}

function entrarCon(d){
  PERMISO = d.token; YO = d.empleado.id;
  $("#puerta").hidden = true; $("#todo").hidden = false;
  const nom = $("#quienEmpleada");
  nom.hidden = false;
  nom.innerHTML = `<span class="inicial">${esc(d.empleado.nombre[0] || "?")}</span>${esc(d.empleado.nombre)}
    <button class="b-out" id="salirSueldos" title="Cerrar y que entre otra">Salir</button>`;
  LIQS = null; DETALLES.clear(); ABIERTOS.clear(); EDITANDO_HOY = false; VER_TODO_COBRADO = false;
  $("#salirSueldos").onclick = () => cerrarPuerta("Listo. El código lo pide de nuevo para entrar.");
  reiniciarRelojQuieta();
  arranque();
}

/* ---------- Valores y comisiones (solo la dueña) ---------- */

/* Cada empleada con su valor hora y cada servicio con su comisión: no hay
   generales. Los valores se ven escritos y se cambian con el lápiz, con Guardar:
   un casillero siempre abierto es un número tipeado sin querer. */
/* ---------- Valores y comisiones ----------
   Igual que el catálogo de Admin: renglones para leer y un panel aparte para
   cambiar. En la lista no se abre ningún casillero. */
let V_EMPS = [], V_ITEMS = [], CAT_C = null, PCT_C = null, ELIGIENDO_C = false, ELEGIDOS = new Set();
const PCTS = [10, 20, 30, 40, 50];
const AVISO_RECALCULO = "Lo que falta pagar se recalcula; lo ya pagado no cambia.";
const conComision = i => i.es_comision && i.comision_pct;
const leQueda = (precio, pct) => Math.round(precio * pct / 100);

async function pintarValores(){
  try{
    [V_EMPS, V_ITEMS] = await Promise.all([
      authFetch("/api/empleados").then(r => r.json()),
      authFetch("/api/items/all").then(r => r.json()),
    ]);
  }catch(e){ toast("No se pudo cargar"); return; }
  V_ITEMS = V_ITEMS.filter(i => !i.es_depilacion);
  pintarEmpleadas();
  pintarComisiones();
}

function pintarEmpleadas(){
  const cont = $("#tablaEmpleadas");
  if(!V_EMPS.length){ cont.innerHTML = `<div class="renglones-vacio"><b>No hay empleadas</b>Se agregan en Admin.</div>`; return; }
  cont.innerHTML = V_EMPS.map(e => {
    const meta = !e.cobra_sueldo ? "No cobra sueldo"
      : e.codigo ? `Código <span class="codigo">${esc(e.codigo)}</span>`
      : e.tiene_pin ? "Su código se ve cuando vuelva a entrar" : "Elige su código al entrar";
    const der = !e.cobra_sueldo ? ""
      : e.fijo_semanal ? `<b>${fmt(e.fijo_semanal)}</b><small>por semana${e.valor_hora ? ` + ${fmt(e.valor_hora)} la hora` : ""}</small>`
      : e.valor_hora != null ? `<b>${fmt(e.valor_hora)}</b><small>la hora</small>`
      : `<span class="falta">Falta el valor hora</span>`;
    return `<button type="button" class="renglon${e.cobra_sueldo ? "" : " apagado"}" data-id="${e.id}">
      <span class="que"><span class="nom">${esc(e.nombre)}</span><span class="meta">${meta}</span></span>
      <span class="der">${der}</span><span class="flecha">${icono("flecha")}</span></button>`;
  }).join("");
  cont.querySelectorAll(".renglon").forEach(r => r.onclick = () => panelEmpleada(V_EMPS.find(e => e.id === Number(r.dataset.id))));
}

function panelEmpleada(e){
  let cobra = !!e.cobra_sueldo;
  const p = abrirPanel({ titulo: e.nombre,
    sub: e.codigo ? `Su código: ${e.codigo}` : !cobra ? "" : e.tiene_pin ? "Su código se ve cuando vuelva a entrar" : "Todavía no eligió su código",
    cuerpo: `
      <div class="interruptor"><span><b>Cobra sueldo</b><small>Aparece para pagar y entra a Sueldos</small></span>
        <button type="button" class="sw" id="eCobra" role="switch" aria-label="Cobra sueldo"></button></div>
      <div class="campo-p" id="eHoraCampo"><label for="eHora">Valor hora</label>
        <div class="plata-in"><span>$</span><input id="eHora" inputmode="numeric" placeholder="0" autocomplete="off"></div></div>
      <div class="campo-p" id="eFijoCampo"><label for="eFijo">Fijo por semana</label>
        <div class="plata-in"><span>$</span><input id="eFijo" inputmode="numeric" placeholder="0" autocomplete="off"></div>
        <p class="ayuda">Se suma cada viernes, desde esta semana.</p></div>`,
    pie: `<span class="separa"></span><button type="button" class="b-out" id="eCancelar">Cancelar</button>
      <button type="button" class="b-ok" id="eGuardar">Guardar</button>`,
  });
  const $p = p.$, hora = $p("#eHora"), fijo = $p("#eFijo");
  hora.value = e.valor_hora ? e.valor_hora.toLocaleString("es-AR") : "";
  fijo.value = e.fijo_semanal ? e.fijo_semanal.toLocaleString("es-AR") : "";
  enPesos(hora); enPesos(fijo);
  const pintarCobra = () => {
    $p("#eCobra").classList.toggle("on", cobra);
    $p("#eCobra").setAttribute("aria-checked", cobra);
    $p("#eHoraCampo").hidden = $p("#eFijoCampo").hidden = !cobra;
  };
  $p("#eCobra").onclick = () => { cobra = !cobra; pintarCobra(); };
  pintarCobra();
  $p("#eCancelar").onclick = p.cerrar;
  const guardar = $p("#eGuardar");
  guardar.onclick = async () => {
    const cuerpo = {};
    if(cobra !== !!e.cobra_sueldo) cuerpo.cobra_sueldo = cobra;
    if(cobra){
      const h = aPesos(hora.value), f = aPesos(fijo.value);
      if(!h && e.valor_hora && !f){ toast("Poné cuánto cobra la hora"); hora.focus(); return; }
      if(h && h !== e.valor_hora) cuerpo.valor_hora = h;
      if(f !== (e.fijo_semanal || 0)) cuerpo.fijo_semanal = f;
    } else if(e.cobra_sueldo && !await confirmar(`${e.nombre} deja de cobrar sueldo.\n\nNo aparece para pagar ni puede entrar a Sueldos, y se le borra el valor hora. Lo ya pagado no cambia.`,
        { si: "Sacarle el sueldo", peligro: true })) return;
    if(!Object.keys(cuerpo).length){ p.cerrar(); return; }
    guardar.disabled = true;
    if(!await guardarValor(`/api/empleados/${e.id}`, cuerpo)){ guardar.disabled = false; return; }
    p.cerrar();
    toast(!cobra ? `${e.nombre} ya no cobra sueldo` : `${e.nombre}: guardado`);
  };
  p.panel.querySelectorAll("input").forEach(i => i.addEventListener("keydown", ev => { if(ev.key === "Enter") guardar.click(); }));
}

/* Solo los que pagan comisión. Lo demás del catálogo se suma con "+ Agregar", y
   uno al que se le saca la comisión sale de la lista. */
function pintarComisiones(){
  const lista = V_ITEMS.filter(conComision);
  const cats = [...new Set(lista.map(i => i.categoria))].sort((a, b) => a.localeCompare(b, "es"));
  if(CAT_C !== null && !cats.includes(CAT_C)) CAT_C = null;
  const buscando = $("#buscaServ").value.trim(), q = sinAcentos(buscando);
  const rail = $("#railCom");
  rail.innerHTML = [[null, "Todas", lista.length], ...cats.map(c => [c, c, lista.filter(i => i.categoria === c).length])]
    .map(([c, t, n]) => `<button type="button" class="cat-pill${!buscando && c === CAT_C ? " on" : ""}">
      <span class="nom">${esc(t)}</span><span class="cuenta">${n}</span></button>`).join("");
  rail.querySelectorAll(".cat-pill").forEach((b, i) => b.onclick = () => {
    CAT_C = i ? cats[i - 1] : null; $("#buscaServ").value = ""; pintarComisiones();
  });

  const enVista = q ? lista.filter(i => sinAcentos(i.nombre).includes(q)) : lista.filter(i => CAT_C === null || i.categoria === CAT_C);
  const pcts = [...new Set(enVista.map(i => i.comision_pct))].sort((a, b) => b - a);
  if(PCT_C !== null && !pcts.includes(PCT_C)) PCT_C = null;
  const vistos = enVista.filter(i => PCT_C === null || i.comision_pct === PCT_C);
  ELEGIDOS = new Set([...ELEGIDOS].filter(id => lista.some(i => i.id === id)));
  const afuera = [...ELEGIDOS].filter(id => !vistos.some(i => i.id === id)).length;
  const todos = vistos.length && vistos.every(i => ELEGIDOS.has(i.id));
  const verCat = !!buscando || CAT_C === null;

  const cont = $("#tablaComisiones");
  cont.classList.toggle("eligiendo", ELIGIENDO_C);
  cont.innerHTML = `<div class="lista-cab">
      <h3>${buscando ? `Buscando "${esc(buscando)}"` : CAT_C === null ? "Todas" : `<span class="nom-cat">${esc(CAT_C)}</span>`}</h3>
      <span class="cuenta">${vistos.length} ${vistos.length === 1 ? "paga" : "pagan"} comisión</span>
      ${pcts.length > 1 ? `<span class="filtro">${[null, ...pcts].map(v => `<button type="button" data-p="${v ?? ""}"
          class="${v === PCT_C ? "on" : ""}">${v === null ? "Todos" : v + "%"}</button>`).join("")}</span>` : ""}</div>
    ${vistos.map(i => {
      const meta = [verCat ? `<span class="cat">${esc(titulo(i.categoria))}</span>` : "",
                    i.es_producto ? `<span class="chip-tipo prod">Producto</span>` : ""].join("");
      return `<button type="button" class="renglon${ELEGIDOS.has(i.id) ? " marcado" : ""}" data-id="${i.id}"${
          ELIGIENDO_C ? ` aria-pressed="${ELEGIDOS.has(i.id)}"` : ""}>
        <span class="sel" aria-hidden="true">${icono("guardar")}</span>
        <span class="que"><span class="nom">${esc(i.nombre)}</span>${meta ? `<span class="meta">${meta}</span>` : ""}</span>
        <span class="der"><b>${i.comision_pct}%</b><small>${fmt(leQueda(i.precio, i.comision_pct))} de ${fmt(i.precio)}</small></span>
        <span class="flecha">${icono("flecha")}</span></button>`;
    }).join("") || `<div class="renglones-vacio">${!lista.length
        ? `<b>Ningún servicio paga comisión todavía</b>Se suman con "+ Agregar".`
        : `<b>Ninguno que pague comisión se llama así</b>Si está en el catálogo, sumalo con "+ Agregar".`}</div>`}
    ${ELIGIENDO_C ? `<div class="barra-varios">
      <span class="cuantos">${ELEGIDOS.size ? plural(ELEGIDOS.size, "elegido", "elegidos") : "Tildá los que quieras"}${
        afuera ? ` <small>· ${afuera} con otro filtro</small>` : ""}</span>
      ${vistos.length ? `<button type="button" class="todos" id="todosCom">${todos ? "Soltar estos" : `Elegir los ${vistos.length}`}</button>` : ""}
      <button type="button" class="b-out" id="sacarCom"${ELEGIDOS.size ? "" : " disabled"}>Sacar comisión</button>
      <button type="button" class="b-tinta" id="ponerCom"${ELEGIDOS.size ? "" : " disabled"}>Poner %</button></div>` : ""}`;

  cont.querySelectorAll(".filtro button").forEach(b => b.onclick = () => { PCT_C = b.dataset.p ? Number(b.dataset.p) : null; pintarComisiones(); });
  cont.querySelectorAll(".renglon").forEach(r => r.onclick = () => {
    const id = Number(r.dataset.id);
    if(!ELIGIENDO_C){ panelComision(V_ITEMS.find(i => i.id === id)); return; }
    ELEGIDOS.has(id) ? ELEGIDOS.delete(id) : ELEGIDOS.add(id);
    pintarComisiones();
  });
  if($("#todosCom")) $("#todosCom").onclick = () => { vistos.forEach(i => todos ? ELEGIDOS.delete(i.id) : ELEGIDOS.add(i.id)); pintarComisiones(); };
  if($("#ponerCom")) $("#ponerCom").onclick = panelPonerVarios;
  if($("#sacarCom")) $("#sacarCom").onclick = sacarVarios;
  $("#variosCom").textContent = ELIGIENDO_C ? "Listo" : "Elegir varios";
  $("#variosCom").className = ELIGIENDO_C ? "b-tinta" : "b-out";
}

function panelComision(it){
  let pct = it.comision_pct;
  const p = abrirPanel({ titulo: it.nombre,
    sub: `${titulo(it.categoria)}${it.es_producto ? " · producto" : ""} · ${fmt(it.precio)} en efectivo`,
    cuerpo: `<div class="campo-p"><span class="rot">Comisión</span><div class="rapidos" id="cPct"></div></div>
      <div class="cuenta-viva" id="cCuenta"></div>
      <p class="ayuda">${AVISO_RECALCULO}</p>`,
    pie: `<button type="button" class="quieto" id="cSacar">Sacar comisión</button><span class="separa"></span>
      <button type="button" class="b-out" id="cCancelar">Cancelar</button><button type="button" class="b-ok" id="cGuardar">Guardar</button>`,
  });
  const $p = p.$;
  const cuenta = () => {
    $p("#cCuenta").innerHTML = pct ? `Por cada uno le quedan <b>${fmt(leQueda(it.precio, pct))}</b>` : "Elegí un porcentaje";
    $p("#cGuardar").disabled = !pct;
  };
  elegirRapido($p("#cPct"), { opciones: PCTS, actual: pct, texto: v => v + "%", otro: "otro %", tope: 100, alCambiar: v => { pct = v; cuenta(); } });
  cuenta();
  $p("#cCancelar").onclick = p.cerrar;
  $p("#cGuardar").onclick = async () => {
    $p("#cGuardar").disabled = true;
    if(!await cambiarComision([it.id], pct)){ $p("#cGuardar").disabled = false; return; }
    p.cerrar(); toast(`${it.nombre}: ${pct}%`); await pintarValores();
  };
  $p("#cSacar").onclick = async () => {
    if(!await confirmar(`${it.nombre} deja de pagar comisión y sale de la lista.\n\n${AVISO_RECALCULO}`, { si: "Sacarle la comisión", peligro: true })) return;
    if(!await cambiarComision([it.id], null)) return;
    p.cerrar(); toast(`${it.nombre} ya no paga comisión`); await pintarValores();
  };
}

function panelPonerVarios(){
  const elegidos = V_ITEMS.filter(i => ELEGIDOS.has(i.id));
  let pct = 0;
  const p = abrirPanel({ centro: true,
    titulo: `Comisión para ${plural(elegidos.length, "servicio", "servicios")}`,
    cuerpo: `<div class="rapidos" id="vPct"></div>
      <div class="tabla-scroll"><table class="previa"><thead><tr><th>Servicio</th><th>Hoy</th><th>Queda</th><th>Le quedan</th></tr></thead>
        <tbody id="vFilas"></tbody></table></div>
      <p class="ayuda">${AVISO_RECALCULO}</p>`,
    pie: `<span class="separa"></span><button type="button" class="b-out" id="vCancelar">Cancelar</button>
      <button type="button" class="b-ok" id="vPoner"></button>`,
  });
  const $p = p.$;
  const pintar = () => {
    $p("#vFilas").innerHTML = elegidos.map(i => `<tr><td>${esc(i.nombre)}</td>
      <td class="${pct && pct !== i.comision_pct ? "viejo" : ""}">${i.comision_pct}%</td>
      <td class="nuevo">${pct ? pct + "%" : "—"}</td><td>${pct ? fmt(leQueda(i.precio, pct)) : "—"}</td></tr>`).join("");
    $p("#vPoner").textContent = pct ? `Poner ${pct}% a ${elegidos.length}` : "Elegí un porcentaje";
    $p("#vPoner").disabled = !pct;
  };
  elegirRapido($p("#vPct"), { opciones: PCTS, actual: 0, texto: v => v + "%", otro: "otro %", tope: 100, alCambiar: v => { pct = v; pintar(); } });
  pintar();
  $p("#vCancelar").onclick = p.cerrar;
  $p("#vPoner").onclick = async () => {
    $p("#vPoner").disabled = true;
    if(!await cambiarComision(elegidos.map(i => i.id), pct)){ $p("#vPoner").disabled = false; return; }
    p.cerrar(); ELEGIDOS = new Set(); ELIGIENDO_C = false;
    toast(`${plural(elegidos.length, "servicio", "servicios")} al ${pct}%`); await pintarValores();
  };
}

async function sacarVarios(){
  const ids = [...ELEGIDOS];
  if(!await confirmar(`${plural(ids.length, "servicio deja", "servicios dejan")} de pagar comisión y salen de la lista.\n\n${AVISO_RECALCULO}`,
      { si: "Sacarles la comisión", peligro: true })) return;
  if(!await cambiarComision(ids, null)) return;
  ELEGIDOS = new Set(); ELIGIENDO_C = false;
  toast(`${plural(ids.length, "servicio", "servicios")} sin comisión`); await pintarValores();
}

/* Sumar a comisiones algo del catálogo que hoy no paga. Si no está, se crea ahí
   mismo: queda en el catálogo de Facturar como si se hubiera cargado en Admin. */
function panelAgregarComision(){
  const fuera = V_ITEMS.filter(i => !conComision(i)).sort((a, b) => a.nombre.localeCompare(b.nombre, "es"));
  const cats = [...new Set(V_ITEMS.map(i => i.categoria))].sort((a, b) => a.localeCompare(b, "es"));
  let elegido = null, creando = null, pct = 0, texto = "", tipo = "serv";
  const p = abrirPanel({ titulo: "Agregar a comisiones", cuerpo: "",
    pie: `<span class="separa"></span><button type="button" class="b-out" id="aCancelar">Cancelar</button>
      <button type="button" class="b-ok" id="aAgregar">Agregar</button>`,
  });
  const $p = p.$, zona = p.panel.querySelector(".panel-cuerpo"), ok = $p("#aAgregar");
  $p("#aCancelar").onclick = p.cerrar;
  const campoPct = `<div class="campo-p"><span class="rot">Comisión</span><div class="rapidos" id="aPct"></div></div><div class="cuenta-viva" id="aCuenta"></div>`;
  const engancharPct = precio => {
    const cuenta = () => {
      const pr = precio();
      $p("#aCuenta").innerHTML = !pct ? "Elegí un porcentaje" : pr ? `Por cada uno le quedan <b>${fmt(leQueda(pr, pct))}</b>` : "Poné el precio para ver cuánto le queda";
      ok.disabled = !pct;
    };
    elegirRapido($p("#aPct"), { opciones: PCTS, actual: pct, texto: v => v + "%", otro: "otro %", tope: 100, alCambiar: v => { pct = v; cuenta(); } });
    cuenta();
    return cuenta;
  };
  const dibujar = () => {
    if(creando !== null){
      zona.innerHTML = `
        <div class="campo-p"><label for="nNom">Nombre</label><input id="nNom" maxlength="60" autocomplete="off"></div>
        <div class="campo-p"><label for="nPrecio">Precio en efectivo</label>
          <div class="plata-in"><span>$</span><input id="nPrecio" inputmode="numeric" placeholder="0" autocomplete="off"></div></div>
        <div class="campo-p"><label for="nCat">Categoría</label>
          <select id="nCat">${cats.map(c => `<option>${esc(c)}</option>`).join("")}<option value="__nueva">+ Nueva categoría…</option></select>
          <input id="nCatNueva" maxlength="60" placeholder="Nombre de la categoría nueva" autocomplete="off" hidden></div>
        <div class="segmento" id="nTipo"><button type="button" data-t="serv">Servicio</button><button type="button" data-t="prod">Producto</button></div>
        ${campoPct}
        <button type="button" class="b-out" id="nVolver" style="align-self:flex-start">Volver a la lista</button>`;
      $p("#nNom").value = creando;
      const cuenta = engancharPct(() => aPesos($p("#nPrecio").value));
      enPesos($p("#nPrecio"), cuenta);
      const sel = $p("#nCat");
      if(!cats.length) sel.value = "__nueva";
      const pintarCat = () => { $p("#nCatNueva").hidden = sel.value !== "__nueva"; };
      sel.onchange = () => { pintarCat(); if(sel.value === "__nueva") $p("#nCatNueva").focus(); };
      pintarCat();
      const pintarTipo = () => {
        $p("#nTipo").querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.t === tipo));
      };
      $p("#nTipo").querySelectorAll("button").forEach(b => b.onclick = () => { tipo = b.dataset.t; pintarTipo(); });
      pintarTipo();
      $p("#nVolver").onclick = () => { creando = null; dibujar(); };
      ok.textContent = "Crear y agregar";
      setTimeout(() => $p(creando ? "#nPrecio" : "#nNom").focus(), 0);
      return;
    }
    if(elegido){
      zona.innerHTML = `<div class="elegido-p"><span><b>${esc(elegido.nombre)}</b>
          <small>${esc(titulo(elegido.categoria))}${elegido.es_producto ? " · producto" : ""} · ${fmt(elegido.precio)}</small></span>
        <button type="button" id="aOtro">Cambiar</button></div>${campoPct}`;
      engancharPct(() => elegido.precio);
      $p("#aOtro").onclick = () => { elegido = null; pct = 0; dibujar(); };
      ok.textContent = "Agregar";
      return;
    }
    zona.innerHTML = `<label class="buscar-ico">${icono("buscar")}
        <input id="aBusca" placeholder="Buscar en el catálogo" aria-label="Buscar en el catálogo" autocomplete="off"></label>
      <div class="busca-lista" id="aLista"></div>`;
    const busca = $p("#aBusca");
    busca.value = texto;
    const filtrar = () => {
      texto = busca.value.trim();
      const qq = sinAcentos(texto);
      const hay = fuera.filter(i => !qq || sinAcentos(i.nombre).includes(qq) || sinAcentos(i.categoria).includes(qq)).slice(0, 60);
      $p("#aLista").innerHTML = hay.map(i => `<button type="button" data-id="${i.id}"><span><b>${esc(i.nombre)}</b>
          <small>${esc(titulo(i.categoria))}${i.es_producto ? " · producto" : ""}</small></span><span>${fmt(i.precio)}</span></button>`).join("")
        + `<button type="button" class="crear" id="aCrear">+ Crear ${texto ? `"${esc(texto)}"` : "uno nuevo"} en el catálogo</button>`;
      $p("#aLista").querySelectorAll("[data-id]").forEach(b => b.onclick = () => { elegido = fuera.find(i => i.id === Number(b.dataset.id)); dibujar(); });
      $p("#aCrear").onclick = () => { creando = texto; dibujar(); };
    };
    busca.oninput = filtrar;
    filtrar();
    ok.textContent = "Elegí uno"; ok.disabled = true;
    setTimeout(() => busca.focus(), 0);
  };
  dibujar();

  ok.onclick = async () => {
    if(creando === null){
      ok.disabled = true;
      if(!await cambiarComision([elegido.id], pct)){ ok.disabled = false; return; }
      p.cerrar(); toast(`${elegido.nombre}: ${pct}%`); CAT_C = null; await pintarValores(); return;
    }
    const nombre = $p("#nNom").value.trim(), precio = aPesos($p("#nPrecio").value);
    const categoria = $p("#nCat").value === "__nueva" ? $p("#nCatNueva").value.trim() : $p("#nCat").value;
    if(!nombre){ toast("Falta el nombre"); $p("#nNom").focus(); return; }
    if(!precio){ toast("Falta el precio"); $p("#nPrecio").focus(); return; }
    if(!categoria){ toast("Falta el nombre de la categoría"); $p("#nCatNueva").focus(); return; }
    ok.disabled = true;
    const r = await authFetch("/api/items", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({nombre, categoria, precio, es_producto: tipo === "prod", es_comision: true, comision_pct: pct})}).catch(() => null);
    if(!r || !r.ok){ ok.disabled = false; toast((r && (await r.json().catch(() => ({}))).detail) || "No se pudo crear"); return; }
    p.cerrar(); toast(`${nombre} creado en ${categoria}, al ${pct}%`); CAT_C = categoria; await pintarValores();
  };
}

// La hoja es de la dueña: al empleado ajustarPorRol() se la saca de la página.
if($("#hojaValores")){
  $("#buscaServ").oninput = pintarComisiones;
  $("#variosCom").onclick = () => { ELIGIENDO_C = !ELIGIENDO_C; ELEGIDOS.clear(); pintarComisiones(); };
  $("#agregarCom").onclick = panelAgregarComision;
  $("#hojaValores .buscar-ico").insertAdjacentHTML("afterbegin", icono("buscar"));
}

async function guardarValor(url, cuerpo){
  const r = await authFetch(url, {method:"PUT", headers:{"Content-Type":"application/json"}, body: JSON.stringify(cuerpo)});
  if(!r.ok){ toast((await r.json().catch(()=>({}))).detail || "No se pudo guardar"); await pintarValores(); return false; }
  await pintarValores();
  return true;
}

async function cambiarComision(ids, pct){
  const r = await authFetch("/api/comisiones", {method:"PUT", headers:{"Content-Type":"application/json"},
    body: JSON.stringify({ids, pct})});
  if(!r.ok){ toast((await r.json().catch(()=>({}))).detail || "No se pudo guardar"); return false; }
  return true;
}

document.querySelectorAll(".solapas button").forEach(b => b.onclick = () => {
  document.querySelectorAll(".solapas button").forEach(x => x.classList.toggle("on", x === b));
  document.querySelectorAll(".hoja").forEach(h => h.hidden = h.id !== b.dataset.hoja);
  if(b.dataset.hoja === "hojaValores") pintarValores();
  else refrescar();
});

if(DUENO){ arranque(); } else { vigilarPantalla(); abrirPuerta(); }
