"use strict";
const $=id=>document.getElementById(id);let csrf="",revision=0,requestGeneration=0;
async function api(path,init){const r=await fetch(path,init);let data;try{data=await r.json()}catch{throw Error("Request failed")}
if(!r.ok)throw Error(data.detail||"Request failed");return data}
const base=()=>"/api/servers/"+encodeURIComponent($("server").value)+"/profile";
function apply(profile){
  revision=profile.revision;$("display").value=profile.display_name;$("handle").value=profile.x_handle;
  $("source").value="keep";$("upload-label").hidden=true;$("file").value="";
  // Only the server-issued exact owner claim can expose the preset choice.
  const owner=$("source").querySelector("[data-owner]");owner.disabled=!profile.owner_brand_available;owner.hidden=owner.disabled;
  $("logo-status").textContent="Current: "+({"owner_brand":"owner brand","discord_avatar":"Discord profile picture","upload":"uploaded logo","none":"none"}[profile.logo_source]||"none")+".";
  $("preview").hidden=profile.logo_source==="none";$("preview").removeAttribute("src");
  if(!$("preview").hidden)$("preview").src=base()+"/logo?revision="+encodeURIComponent(profile.revision);
}
$("preview").onerror=()=>{$("preview").hidden=true};
$("server").onchange=async()=>{
  const gen=++requestGeneration;$("form").hidden=true;$("status").textContent="";
  $("preview").hidden=true;$("preview").removeAttribute("src");
  if(!$("server").value)return;
  try{const p=await api(base());if(gen!==requestGeneration)return;apply(p);$("form").hidden=false;}
  catch(e){if(gen===requestGeneration)$("status").textContent=e.message;}
};
$("source").onchange=()=>{$("upload-label").hidden=$("source").value!=="upload";};
function base64(file){return new Promise((resolve,reject)=>{let f=new FileReader();f.onerror=()=>reject(Error("Could not read image"));f.onload=()=>resolve(String(f.result).split(",")[1]);f.readAsDataURL(file)})}
$("form").onsubmit=async(event)=>{
  event.preventDefault();let gen=requestGeneration;const endpoint=base();
  $("save").disabled=true;$("status").textContent="Saving…";
  try{
    const body={revision,display_name:$("display").value,x_handle:$("handle").value,logo_source:$("source").value};
    if(body.logo_source==="upload"){const file=$("file").files[0];if(!file||file.size>512*1024)throw Error("Choose a logo up to 512 KB");body.image_b64=await base64(file);}
    if(gen!==requestGeneration)return;
    const p=await api(endpoint,{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf},body:JSON.stringify(body)});
    if(gen!==requestGeneration)return;apply(p);$("status").textContent="Your profile is saved.";
  }catch(e){if(gen===requestGeneration)$("status").textContent=e.message;}
  finally{$("save").disabled=false;}
};
(async()=>{
  try{const me=await api("/api/me"),data=await api("/api/servers");csrf=me.csrf;
    $("login").hidden=true;$("profile").hidden=false;
    for(const guild of data.servers.filter(g=>g.configured)){const option=document.createElement("option");option.value=guild.id;option.textContent=guild.name;$("server").append(option)}
    const id=new URLSearchParams(location.search).get("server"),available=[...$("server").options].slice(1).map(o=>o.value);
    if(id&&available.includes(id)){$("server").value=id;await $("server").onchange();}
    else if(available.length===1){$("server").value=available[0];await $("server").onchange();}
    else if(!available.length)$("status").textContent="A server manager must finish setup before you can create a profile.";
  }catch{}
})();
