/* Horas en el local y trabajos con comisión de cada una, por semana de sábado a
   viernes, en Reportes. `query` es el período de la pantalla; las semanas las
   arma el backend, enteras. Las clases van con "ht-": Reportes tiene sus propios
   .tip y .leyenda, para los gráficos de líneas. */
let FILTRO_HT = "todas";
const TIP_HT = Object.assign(document.createElement("div"), {className: "ht-tip", hidden: true});
document.body.appendChild(TIP_HT);
addEventListener("scroll", () => TIP_HT.hidden = true, { passive: true });

async function panelRegistro(cont, query){
  let datos;
  try{ datos = await (await authFetch("/api/sueldos/registro?" + query)).json(); }
  catch(e){ cont.innerHTML = `<p class="muted">No se pudo cargar.</p>`; return; }
  if(!datos.empleadas.length){ cont.innerHTML = `<p class="muted">No hay horas cargadas en el período.</p>`; return; }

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
    cont.innerHTML = `
      <div class="ht-filtros">${["todas", ...SERIES.map(s => s.nombre)].map(nom =>
        `<button class="ht-chip${FILTRO_HT === nom ? " on" : ""}" data-n="${esc(nom)}">${nom === "todas" ? "Todas" : esc(nom)}</button>`).join("")}</div>
      ${series.length > 1 ? `<div class="ht-leyenda">${series.map(s => `<span><i style="background:${s.color}"></i>${esc(s.nombre)}</span>`).join("")}</div>` : ""}
      <div class="ht-graficos">
        ${barras(series, "minutos", "Horas en el local", "por semana, de sábado a viernes")}
        ${barras(series, "trabajos", "Trabajos con comisión", "por semana")}
      </div>
      <div class="tabla-scroll"><table class="ht-tabla">
        <thead><tr><th>${datos.semanas.length === 1 ? "1 semana" : datos.semanas.length + " semanas"}</th><th>En el local</th><th>Faltas</th><th>Trabajos</th><th>Tiempo en trabajos</th><th>Comisiones</th></tr></thead>
        <tbody>${filas.map(([s, t]) => `<tr><td><i style="background:${s.color}"></i><b>${esc(s.nombre)}</b></td>${celdas(t)}</tr>`).join("")}
        ${series.length > 1 ? `<tr class="tot"><td>Todas</td>${celdas(total)}</tr>` : ""}</tbody></table></div>`;
    cont.querySelectorAll(".ht-chip").forEach(b => b.onclick = () => { FILTRO_HT = b.dataset.n; pintar(); });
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
