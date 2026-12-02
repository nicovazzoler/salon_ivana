/* Horas en el local y trabajos con comisión de cada una, por semana de sábado a
   viernes, en Reportes. Tiene su propio período —una semana, un mes o dos fechas—
   y nunca antes del arranque de los sueldos, que lo dice el backend. Las clases
   van con "ht-": Reportes tiene sus propios .tip y .leyenda. */
let FILTRO_HT = "todas";
const HT = { modo: "semana", ref: null, desde: "", hasta: "", arranque: null };
const TIP_HT = Object.assign(document.createElement("div"), {className: "ht-tip", hidden: true});
document.body.appendChild(TIP_HT);
addEventListener("scroll", () => TIP_HT.hidden = true, { passive: true });

const MESES_HT = ["Enero","Febrero","Marzo","Abril","Mayo","Junio","Julio","Agosto",
                  "Septiembre","Octubre","Noviembre","Diciembre"];
// Hoy en argentino: toISOString() pasa a UTC y después de las 21 da el día siguiente.
const hoyHT = () => new Date(Date.now() - 3 * 3600 * 1000).toISOString().slice(0, 10);
function sumarHT(iso, n){
  const [a, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(a, m - 1, d + n)).toISOString().slice(0, 10);
}
function sabadoDe(iso){
  const [a, m, d] = iso.split("-").map(Number);
  return sumarHT(iso, -((new Date(Date.UTC(a, m - 1, d)).getUTCDay() + 1) % 7));
}
function mesDe(iso, n = 0){
  const [a, m] = iso.split("-").map(Number);
  const ini = new Date(Date.UTC(a, m - 1 + n, 1)), fin = new Date(Date.UTC(a, m + n, 0));
  return [ini.toISOString().slice(0, 10), fin.toISOString().slice(0, 10)];
}
const dmHT = iso => { const [, m, d] = iso.split("-").map(Number); return `${d}/${m}`; };

function rangoHT(){
  if(HT.modo === "semana"){ const s = sabadoDe(HT.ref); return [s, sumarHT(s, 6)]; }
  if(HT.modo === "mes") return mesDe(HT.ref);
  return [HT.desde, HT.hasta];
}
// El período de al lado: una semana o un mes para atrás o para adelante.
function pasoHT(n){
  return HT.modo === "semana" ? sumarHT(HT.ref, 7 * n) : mesDe(HT.ref, n)[0];
}

function controlesHT(){
  const hoy = hoyHT(), [desde, hasta] = rangoHT();
  const modos = [["semana", "Semana"], ["mes", "Mes"], ["rango", "Elegir fechas"]].map(([k, t]) =>
    `<button class="ht-chip${HT.modo === k ? " on" : ""}" data-modo="${k}">${t}</button>`).join("");
  let nav;
  if(HT.modo === "rango"){
    const min = HT.arranque ? ` min="${HT.arranque}"` : "";
    nav = `<input type="date" id="htDesde" value="${desde}"${min} max="${hoy}" aria-label="Desde">
           <span class="muted">a</span>
           <input type="date" id="htHasta" value="${hasta}"${min} max="${hoy}" aria-label="Hasta">`;
  } else {
    const antes = rangoDe(pasoHT(-1)), despues = rangoDe(pasoHT(1));
    const rot = HT.modo === "semana"
      ? `Del sáb ${dmHT(desde)} al vie ${dmHT(hasta)}`
      : `${MESES_HT[Number(desde.slice(5, 7)) - 1]} ${desde.slice(0, 4)}`;
    nav = `<button class="b-out btn-mini" data-paso="-1" aria-label="Anterior"${HT.arranque && antes[1] < HT.arranque ? " disabled" : ""}>‹</button>
           <span class="ht-rot">${rot}</span>
           <button class="b-out btn-mini" data-paso="1" aria-label="Siguiente"${despues[0] > hoy ? " disabled" : ""}>›</button>`;
  }
  return `<div class="ht-periodo"><div class="ht-filtros">${modos}</div><div class="ht-nav">${nav}</div></div>`;
}
function rangoDe(ref){
  const guardado = HT.ref; HT.ref = ref;
  const r = rangoHT(); HT.ref = guardado;
  return r;
}

function engancharControlesHT(cont){
  cont.querySelectorAll("[data-modo]").forEach(b => b.onclick = () => {
    if(HT.modo === b.dataset.modo) return;
    const [desde, hasta] = rangoHT();
    HT.modo = b.dataset.modo;
    if(HT.modo === "rango"){ HT.desde = desde; HT.hasta = hasta > hoyHT() ? hoyHT() : hasta; }
    panelRegistro(cont);
  });
  cont.querySelectorAll("[data-paso]").forEach(b => b.onclick = () => {
    HT.ref = pasoHT(Number(b.dataset.paso)); panelRegistro(cont);
  });
  const d = cont.querySelector("#htDesde"), h = cont.querySelector("#htHasta");
  if(d) d.onchange = h.onchange = () => {
    if(!d.value || !h.value) return;
    [HT.desde, HT.hasta] = d.value <= h.value ? [d.value, h.value] : [h.value, d.value];
    panelRegistro(cont);
  };
}

async function panelRegistro(cont){
  if(!HT.ref) HT.ref = hoyHT();
  const [desde, hasta] = rangoHT();
  let datos;
  try{ datos = await (await authFetch(`/api/sueldos/registro?desde=${desde}&hasta=${hasta}`)).json(); }
  catch(e){ cont.innerHTML = `<p class="muted">No se pudo cargar.</p>`; return; }
  HT.arranque = datos.arranque || null;
  if(HT.modo === "rango"){ HT.desde = datos.desde; HT.hasta = datos.hasta; }
  if(!datos.empleadas.length){
    cont.innerHTML = controlesHT() + `<p class="muted">No hay horas cargadas en el período.</p>`;
    engancharControlesHT(cont);
    return;
  }

  // El color es de la persona y no del lugar en la lista: filtrar no repinta a nadie.
  // Más de cuatro no tienen color propio y van juntas en "Otras".
  const SERIES = datos.empleadas.slice(0, datos.empleadas.length > 4 ? 3 : 4)
    .map((e, i) => ({ nombre: e.nombre, color: `var(--serie-${i + 1})`, semanas: e.semanas }));
  if(datos.empleadas.length > 4){
    const resto = datos.empleadas.slice(3);
    SERIES.push({ nombre: "Otras", color: "var(--serie-otras)",
      semanas: datos.semanas.map((_, i) => resto.reduce((a, e) => {
        for(const k in a) a[k] += e.semanas[i][k];
        return a;
      }, { minutos: 0, faltas: 0, trabajos: 0, minutos_trabajos: 0, comisiones: 0 })) });
  }
  if(FILTRO_HT !== "todas" && !SERIES.some(s => s.nombre === FILTRO_HT)) FILTRO_HT = "todas";
  const pesos = n => "$" + (n || 0).toLocaleString("es-AR");
  const horas = m => { const h = Math.floor(m / 60), r = m % 60; return h ? `${h} h${r ? " " + String(r).padStart(2, "0") : ""}` : `${r} min`; };
  const dm = iso => { const [, m, d] = iso.split("-").map(Number); return `${d}/${m}`; };

  function escala(max, pasos){
    const paso = pasos.find(p => max / p <= 4) || pasos[pasos.length - 1];
    return { paso, tope: Math.max(paso, Math.ceil(max / paso) * paso) };
  }

  function barras(series, campo, titulo, sub){
    const W = 420, H = 210, L = 38, B = 24, T = 8, n = datos.semanas.length;
    const ancho = (W - L) / n, bw = Math.min(26, ancho - 10);
    const tot = datos.semanas.map((_, i) => series.reduce((a, s) => a + s.semanas[i][campo], 0));
    const { paso, tope } = campo === "minutos" ? escala(Math.max(...tot), [300, 600, 1200, 2400, 4800, 9600])
                                               : escala(Math.max(...tot), [5, 10, 20, 50, 100, 200]);
    const y = v => T + (H - T - B) * (1 - v / tope);
    let g = "";
    for(let v = 0; v <= tope; v += paso)
      g += `<line class="${v ? "grilla" : "base"}" x1="${L}" x2="${W}" y1="${y(v)}" y2="${y(v)}"/>`
         + `<text class="eje" x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${campo === "minutos" ? v / 60 + " h" : v}</text>`;
    datos.semanas.forEach((s, i) => {
      const x = L + i * ancho + (ancho - bw) / 2, actual = s.en_curso;
      const con = series.filter(se => se.semanas[i][campo]);
      let acc = 0;
      con.forEach((se, k) => {
        const v = se.semanas[i][campo], y0 = y(acc), y1 = y(acc + v);
        // 2px de fondo entre un tramo y el de abajo; el de arriba lleva las puntas redondeadas.
        const alto = Math.max(0, y0 - y1 - (k ? 2 : 0));
        const op = actual ? ' fill-opacity=".55"' : "";
        g += k === con.length - 1 && alto > 4
          ? `<path d="M${x},${y1 + alto} V${y1 + 4} Q${x},${y1} ${x + 4},${y1} H${x + bw - 4} Q${x + bw},${y1} ${x + bw},${y1 + 4} V${y1 + alto} Z" fill="${se.color}"${op}/>`
          : `<rect x="${x}" y="${y1}" width="${bw}" height="${alto}" fill="${se.color}"${op}/>`;
        acc += v;
      });
      g += `<text class="eje" x="${x + bw / 2}" y="${H - 6}" text-anchor="middle">${actual ? "esta" : dm(s.desde)}</text>`;
      g += `<rect class="col-hit" data-i="${i}" x="${L + i * ancho}" y="${T}" width="${ancho}" height="${H - T - B}" rx="6"/>`;
    });
    return `<div class="ht-graf" data-campo="${campo}"><h3>${titulo}</h3><div class="sub">${sub}</div>
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${titulo}">${g}</svg></div>`;
  }

  function pintar(){
    const series = FILTRO_HT === "todas" ? SERIES : SERIES.filter(s => s.nombre === FILTRO_HT);
    const suma = s => s.semanas.reduce((a, x) => ({ minutos: a.minutos + x.minutos, trabajos: a.trabajos + x.trabajos,
      minutos_trabajos: a.minutos_trabajos + x.minutos_trabajos, comisiones: a.comisiones + x.comisiones,
      faltas: a.faltas + (x.faltas || 0) }),
      { minutos: 0, faltas: 0, trabajos: 0, minutos_trabajos: 0, comisiones: 0 });
    const filas = series.map(s => [s, suma(s)]);
    const total = filas.reduce((a, [, t]) => { for(const k in a) a[k] += t[k]; return a; },
      { minutos: 0, faltas: 0, trabajos: 0, minutos_trabajos: 0, comisiones: 0 });
    const celdas = t => `<td>${horas(t.minutos)}</td><td>${t.faltas || "—"}</td><td>${t.trabajos}</td><td>${horas(t.minutos_trabajos)}</td><td>${pesos(t.comisiones)}</td>`;
    // Con una sola semana el gráfico es una barra: alcanza con la tabla.
    const unaSemana = datos.semanas.length === 1;
    cont.innerHTML = controlesHT() + `
      <div class="ht-filtros">${["todas", ...SERIES.map(s => s.nombre)].map(nom =>
        `<button class="ht-chip${FILTRO_HT === nom ? " on" : ""}" data-n="${esc(nom)}">${nom === "todas" ? "Todas" : esc(nom)}</button>`).join("")}</div>
      ${unaSemana ? "" : `${series.length > 1 ? `<div class="ht-leyenda">${series.map(s => `<span><i style="background:${s.color}"></i>${esc(s.nombre)}</span>`).join("")}</div>` : ""}
      <div class="ht-graficos">
        ${barras(series, "minutos", "Horas en el local", "por semana, de sábado a viernes")}
        ${barras(series, "trabajos", "Trabajos con comisión", "por semana")}
      </div>`}
      <div class="tabla-scroll"><table class="ht-tabla">
        <thead><tr><th>${datos.semanas.length === 1 ? "1 semana" : datos.semanas.length + " semanas"}</th><th>En el local</th><th>Faltas</th><th>Trabajos</th><th>Tiempo en trabajos</th><th>Comisiones</th></tr></thead>
        <tbody>${filas.map(([s, t]) => `<tr><td><i style="background:${s.color}"></i><b>${esc(s.nombre)}</b></td>${celdas(t)}</tr>`).join("")}
        ${series.length > 1 ? `<tr class="tot"><td>Todas</td>${celdas(total)}</tr>` : ""}</tbody></table></div>`;
    engancharControlesHT(cont);
    cont.querySelectorAll(".ht-chip[data-n]").forEach(b => b.onclick = () => { FILTRO_HT = b.dataset.n; pintar(); });
    cont.querySelectorAll(".col-hit").forEach(r => {
      const mostrar = ev => {
        const i = Number(r.dataset.i), s = datos.semanas[i], campo = r.closest(".ht-graf").dataset.campo;
        const val = se => campo === "minutos" ? horas(se.semanas[i].minutos) : String(se.semanas[i].trabajos);
        TIP_HT.innerHTML = `<b>${s.en_curso ? "Esta semana" : `Del ${dm(s.desde)} al ${dm(s.hasta)}`}</b>`
          + series.map(se => `<div class="t"><i style="background:${se.color}"></i><span>${esc(se.nombre)}</span><span>${val(se)}</span></div>`).join("");
        TIP_HT.hidden = false;
        TIP_HT.style.left = Math.min(ev.clientX + 14, innerWidth - TIP_HT.offsetWidth - 8) + "px";
        TIP_HT.style.top = (ev.clientY + 14) + "px";
      };
      r.onpointermove = mostrar;
      r.onpointerdown = mostrar;
      r.onpointerleave = () => TIP_HT.hidden = true;
    });
  }
  pintar();
}
