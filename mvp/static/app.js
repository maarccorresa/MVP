"use strict";
const fields = {
  nombre_completo:"Nombre completo", nombre:"Nombre", apellido:"Primer apellido",
  apellido_1:"Segundo apellido", telefono:"Teléfonos", correo:"Correos",
  dni:"DNI / NIE", calle:"Calle / dirección", calle_1:"Calle 1 / dirección 2",
  pais:"País", banco:"Banco", iban:"IBAN", ip:"IP"
};
const el = id => document.getElementById(id);
let current = null, next = null, selection = new Map(), busy = false;
for (const [value,label] of Object.entries(fields)) {
  const option = document.createElement("option"); option.value=value; option.textContent=label; el("field").append(option);
}
async function api(path, body) {
  const response = await fetch(path, body===undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json","X-MVP-Request":"1"}, body:JSON.stringify(body)
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "No se pudo completar la operación.");
  return data;
}
async function status() {
  try {
    const data=await api("/api/status");
    for (const key of ["processed","created","matched","skipped"]) {
      el(key).textContent=data.jobs.reduce((sum,j)=>sum+Number(j[key]||0),0).toLocaleString("es-ES");
    }
    const counts=Object.fromEntries(data.jobs.map(j=>[j.status,j.jobs]));
    el("import-status").textContent=`${counts.running||0} en curso · ${counts.done||0} completadas · ${counts.failed||0} con errores`+(data.errors.length?" · "+data.errors.join(" "):"");
    el("import-status").classList.toggle("error", Boolean(counts.failed));
  } catch(e) { el("import-status").textContent=e.message; }
}
function updateSelection() {
  el("merge-panel").hidden = !selection.size;
  el("selection").textContent = [...selection.values()].map(p=>"#"+p.id+" "+(p.nombre_completo[0]||"Sin nombre completo")).join("  /  ");
  el("merge-button").disabled = selection.size!==2;
  document.querySelectorAll("input[data-client]").forEach(box=>{
    box.checked=selection.has(Number(box.dataset.client));
    box.disabled=selection.size>=2&&!box.checked;
  });
}
function card(person) {
  const article=document.createElement("article"); article.className="client";
  const head=document.createElement("div"); head.className="client-head";
  const info=document.createElement("div");
  const name=document.createElement("h3"); name.textContent=person.nombre_completo[0]||[person.nombre[0],person.apellido[0]].filter(Boolean).join(" ")||"Sin nombre completo";
  const id=document.createElement("span"); id.className="muted small"; id.textContent="Cliente #"+person.id;
  info.append(name,id);
  const label=document.createElement("label");
  const checkbox=document.createElement("input"); checkbox.type="checkbox"; checkbox.dataset.client=person.id; checkbox.checked=selection.has(person.id);
  checkbox.addEventListener("change",()=>{if(checkbox.checked&&selection.size<2)selection.set(person.id,person);else selection.delete(person.id);updateSelection();});
  label.append(checkbox,document.createTextNode("Seleccionar"));
  head.append(info,label);
  const grid=document.createElement("div"); grid.className="fields";
  for(const [key,title] of Object.entries(fields)){
    if(!person[key]?.length)continue;
    const dl=document.createElement("dl");const dt=document.createElement("dt");dt.textContent=title;dl.append(dt);
    for(const value of person[key]){const dd=document.createElement("dd");dd.textContent=value;dl.append(dd);}
    grid.append(dl);
  }
  article.append(head,grid);return article;
}
async function runSearch(append=false) {
  if(busy||!current)return;
  busy=true;el("more").disabled=true;
  const request={...current,after:append?next:0};
  if(!append){el("results").replaceChildren();next=null;}
  el("result-status").textContent="Buscando…";
  el("result-status").classList.remove("error");
  try{
    const data=await api("/api/search",request);
    for(const person of data.results)el("results").append(card(person));
    next=data.next;
    const total=el("results").querySelectorAll(".client").length;
    el("result-status").textContent=total?total+" fichas mostradas":"Sin coincidencias.";
    if(!total){const empty=document.createElement("div");empty.className="empty";empty.textContent="No se han encontrado clientes. Prueba otro campo o comprueba que la importación ha terminado.";el("results").append(empty);}
    el("more").hidden=!next;updateSelection();
  }catch(e){el("result-status").textContent=e.message;el("result-status").classList.add("error");}
  finally{busy=false;el("more").disabled=false;}
}
el("search-form").addEventListener("submit",e=>{e.preventDefault();if(busy)return;current={query:el("query").value,field:el("field").value};runSearch();});
el("refresh").addEventListener("click",status);
el("more").addEventListener("click",()=>runSearch(true));
el("clear").addEventListener("click",()=>{selection.clear();updateSelection();});
el("merge-button").addEventListener("click",async()=>{
  if(selection.size!==2)return;
  const [keep,other]=selection.keys();
  if(!window.confirm(`¿Unir las fichas #${keep} y #${other}? Comprueba que pertenecen a la misma persona. No hay deshacer automático.`))return;
  el("merge-button").disabled=true;
  try{await api("/api/merge",{keep,other,confirm:true});selection.clear();updateSelection();await runSearch();await status();}
  catch(e){window.alert(e.message);updateSelection();}
});
status();setInterval(status,5000);
