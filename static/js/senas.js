/* Señas: plata que la clienta deja adelantada, sin atarla a ningún ticket.

   Cada una es de peluquería o de depilación y salda solo lo de su negocio. Un
   solo dibujante para las pantallas que las toman. La plata entra a la caja el
   día que se cobra la seña; al aplicarla, ese abono salda la cuenta y nada más. */

const _escSena = s => String(s ?? "").replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const _plataSena = n => "$" + (n || 0).toLocaleString("es-AR");

/* Lo que le queda libre a una seña, en la lista de transferencia (el número que
   se le dijo) y en la de efectivo. Los calcula el backend, el mismo que la aplica. */
const valorSena = s => s.valor || 0;
const valorSenaEfectivo = s => s.valor_efectivo || 0;
/* Lo que se le dijo a la clienta: la de peluquería en efectivo se dice en
   efectivo, como el precio de un producto; las otras, en transferencia. */
const enEfectivoSena = s => s.negocio === "pelu" && s.con_descuento && s.forma_pago === "Efectivo";
const dichoSena = s => enEfectivoSena(s) ? valorSenaEfectivo(s) : valorSena(s);

let _FORMAS_SENA = null;
async function formasParaSena(){
  if(!_FORMAS_SENA){
    try{
      const c = await (await authFetch("/api/config")).json();
      _FORMAS_SENA = c.formas_pago || ["Efectivo", "Transferencia"];
    }catch(e){ _FORMAS_SENA = ["Efectivo", "Transferencia"]; }
  }
  return _FORMAS_SENA;
}

/* El formulario para tomar una seña. `alGuardar` recibe la seña creada, así cada
   pantalla refresca lo suyo sin que este archivo sepa cómo. Cuánto tapa de una
   factura se calcula al facturar, no acá. */
const MONTOS_SENA = [5000, 10000, 15000];
const NEGOCIOS_SENA = { pelu: "Peluquería", depi: "Depilación" };

/* `negocio` lo pone la pantalla que ya lo sabe; sin él (la ficha) se elige, y sin
   elegir no se guarda: una seña en el negocio equivocado no salda nunca. */
function panelSena(clienteId, nombre, alGuardar, negocio){
  const pan = document.createElement("div");
  pan.className = "panel-sena";
  // Sin clienta puesta, el formulario la pide: la seña se toma de la pantalla
  // de depilación, donde la lista es de TODAS, así que a quién es se dice acá.
  const eligeCliente = !clienteId;
  let elegido = clienteId || null;
  pan.innerHTML = `
    <div class="cab">
      <b>${eligeCliente ? "Tomar una seña" : "Seña de " + _escSena(nombre || "")}</b>
    </div>
    <div class="campos">
      ${eligeCliente ? `<div class="campo ancho sCli"><label>Cliente</label>
        <input class="sNombre" autocomplete="off" maxlength="80" placeholder="Buscar o escribir el nombre">
        <div class="cli-drop sDrop"></div></div>` : ""}
      <div class="campo"><label>De cuánto es</label>
        <input type="number" class="sMonto" min="1" inputmode="numeric" placeholder="0"></div>
      <div class="campo"><label>Con qué paga</label><select class="sForma"></select></div>
      ${negocio ? "" : `<div class="campo"><label>Para</label><div class="montos sNegocio">${
        Object.entries(NEGOCIOS_SENA).map(([k, v]) =>
          `<button type="button" class="b-out btn-mini" data-negocio="${k}">${v}</button>`).join("")}</div></div>`}
    </div>
    <div class="montos">${MONTOS_SENA.map(m =>
      `<button type="button" class="b-out btn-mini sTipico" data-m="${m}">${_plataSena(m)}</button>`).join("")}</div>
    <div class="acc">
      <button class="b-ok sGuardar">Tomar la seña</button>
      <button class="b-out sCancelar">Cancelar</button>
    </div>`;

  formasParaSena().then(fs => {
    pan.querySelector(".sForma").innerHTML =
      fs.map(f => `<option${f === "Efectivo" ? " selected" : ""}>${_escSena(f)}</option>`).join("");
    pintarBoton();
  });

  let elegidoNegocio = negocio || null;
  const valor = () => aPesos(pan.querySelector(".sMonto").value);
  function pintarBoton(){
    const v = valor(), forma = pan.querySelector(".sForma").value;
    pan.querySelector(".sGuardar").textContent = v > 0
      ? `Cobrar ${_plataSena(v)}${forma === "Efectivo" ? " en efectivo" : ""}` : "Tomar la seña";
  }
  pan.querySelector(".sMonto").addEventListener("input", pintarBoton);
  pan.querySelector(".sForma").addEventListener("change", pintarBoton);

  pan.querySelectorAll("[data-negocio]").forEach(b => b.onclick = () => {
    elegidoNegocio = b.dataset.negocio;
    pan.querySelectorAll("[data-negocio]").forEach(x => x.classList.toggle("on", x === b));
    pintarBoton();
  });
  pan.querySelector(".sCancelar").onclick = () => pan.remove();
  pan.querySelectorAll(".sTipico").forEach(b => {
    b.onclick = () => { pan.querySelector(".sMonto").value = b.dataset.m; pintarBoton(); };
  });

  if(eligeCliente){
    const inp = pan.querySelector(".sNombre"), drop = pan.querySelector(".sDrop");
    let t;
    inp.addEventListener("input", () => {
      elegido = null;
      clearTimeout(t);
      const q = inp.value.trim();
      if(!q){ drop.style.display = "none"; return; }
      t = setTimeout(async () => {
        const res = await (await authFetch("/api/clientes?q=" + encodeURIComponent(q))).json();
        if(!res.length){ drop.style.display = "none"; return; }
        drop.innerHTML = res.slice(0, 8).map(c => `
          <div class="cli-opt" data-id="${c.id}" data-nom="${_escSena(c.nombre)}">
            <b>${_escSena(c.nombre)}</b></div>`).join("");
        drop.style.display = "block";
      }, 200);
    });
    drop.addEventListener("click", e => {
      const o = e.target.closest(".cli-opt"); if(!o) return;
      elegido = Number(o.dataset.id); inp.value = o.dataset.nom;
      drop.style.display = "none";
      pan.querySelector(".sMonto").focus();
    });
  }

  pan.querySelector(".sGuardar").onclick = async () => {
    const v = valor();
    if(v <= 0){ toast("Poné de cuánto es la seña"); pan.querySelector(".sMonto").focus(); return; }
    if(!elegidoNegocio){ toast("Elegí si es de peluquería o de depilación"); return; }
    if(eligeCliente && !elegido){
      // Tipeó un nombre y no lo eligió de la lista: si existe tal cual es esa,
      // y si no se pregunta antes de crearla. Una seña a nombre de una clienta
      // escrita apenas distinto no se le aplica nunca.
      const nom = pan.querySelector(".sNombre").value.trim();
      if(!nom){ toast("Decí de quién es la seña"); pan.querySelector(".sNombre").focus(); return; }
      const res = await (await authFetch("/api/clientes?q=" + encodeURIComponent(nom))).json();
      const igual = res.find(c => c.nombre.toLowerCase() === nom.toLowerCase());
      if(igual){ elegido = igual.id; }
      else {
        if(!await confirmar(`"${nom}" no está en la lista de clientes.\n\n¿Lo creamos?`, { si: "Crear" })) return;
        const rc = await authFetch("/api/clientes", {method:"POST",
          headers:{"Content-Type":"application/json"}, body: JSON.stringify({nombre: nom})});
        if(!rc.ok){ toast((await rc.json().catch(()=>({}))).detail || "No se pudo crear"); return; }
        elegido = (await rc.json()).id;
      }
    }
    // Se escribe lo que ENTRA, como el precio de efectivo de un producto. Lo que
    // vale en transferencia lo calcula el backend.
    const r = await authFetch("/api/senas", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({cliente_id: elegido, monto: v, negocio: elegidoNegocio,
                            forma_pago: pan.querySelector(".sForma").value})});
    if(!r.ok){ toast((await r.json().catch(()=>({}))).detail || "No se pudo"); return; }
    const s = await r.json();
    pan.remove();
    if(alGuardar) alGuardar(s);
    // El papel es opcional: la seña ya quedó registrada. Se ofrece acá y no se
    // imprime solo porque casi siempre alcanza con que esté anotada.
    if(await confirmar(`Seña de ${_plataSena(s.monto)} anotada.\n\n¿Le imprimimos el recibo?`, { si: "Imprimir", no: "No" }))
      location.href = `/ticket?tipo=sena&id=${s.id}`;
  };
  pan.querySelector(".sMonto").addEventListener("keydown", e => {
    if(e.key === "Enter"){ e.preventDefault(); pan.querySelector(".sGuardar").click(); }
  });
  setTimeout(() => pan.querySelector(eligeCliente ? ".sNombre" : ".sMonto").focus(), 0);
  return pan;
}

/* La lista de señas de una clienta, para la ficha. Las usadas se ven igual: es
   la prueba de que esa plata ya se descontó, y sin ellas parecería que se perdió.

   Se ven las tres últimas y el resto se pide: una clienta de años tiene veinte,
   y lo que se viene a mirar es si tiene algo a favor HOY. */
const _TOPE_SENAS = 3;
function pintarSenas(cont, senas, alAnular, todas){
  if(!senas.length){
    cont.innerHTML = `<p class="muted" style="margin:0;">Sin señas.</p>`;
    return;
  }
  // /api/senas ya las da de la más nueva a la más vieja, que es el orden en el
  // que se miran: lo primero que se busca es lo último que dejó.
  const sobran = senas.length - _TOPE_SENAS;
  const visibles = todas ? senas : senas.slice(0, _TOPE_SENAS);
  cont.innerHTML = "";
  visibles.forEach(s => {
    const enEfvo = enEfectivoSena(s);
    const aclara = s.valor_total === s.monto ? ""
      : enEfvo ? ` (vale ${_plataSena(s.valor_total)} por transferencia)` : ` (entraron ${_plataSena(s.monto)})`;
    const fila = document.createElement("div");
    fila.className = "sena-fila" + (s.usada ? " usada" : "") + (s.anulada ? " anulada" : "");
    fila.innerHTML = `
      <div>
        <b>${_plataSena(enEfvo ? s.monto : s.valor_total)}</b>
        <span class="det">N-${String(s.numero || 0).padStart(5,"0")} · ${NEGOCIOS_SENA[s.negocio] || ""} · ${s.fecha} · ${_escSena(s.forma_pago || "")}${aclara}${
          s.notas ? " · " + _escSena(s.notas) : ""}</span>
      </div>
      <span class="estado">${s.anulada ? "devuelta"
        : s.usada ? `usada en N-${String(s.comprobante_numero || 0).padStart(5,"0")}`
        : s.parcial ? `le quedan ${_plataSena(dichoSena(s))} a favor`
        : "a favor"}${
        (s.estuvo_en || []).length ? ` · estuvo en ${s.estuvo_en.join(", ")}, anulado` : ""}</span>`;
    const imp = document.createElement("a");
    imp.className = "b-out"; imp.innerHTML = icono("impresora") + " Recibo";
    imp.href = `/ticket?tipo=sena&id=${s.id}`;
    fila.appendChild(imp);
    if(!s.usada && !s.parcial && !s.anulada && alAnular && getRol() === "dueno"){
      const b = document.createElement("button");
      b.className = "b-out"; b.textContent = "Devolver";
      b.onclick = () => alAnular(s);
      fila.appendChild(b);
    }
    cont.appendChild(fila);
  });
  if(!todas && sobran > 0){
    const mas = document.createElement("button");
    mas.className = "b-out btn-mini ver-mas-senas";
    mas.textContent = sobran === 1 ? "Ver la otra" : `Ver las ${sobran} restantes`;
    mas.onclick = () => pintarSenas(cont, senas, alAnular, true);
    cont.appendChild(mas);
  }
}
