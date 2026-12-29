"use strict";
const el=id=>document.getElementById(id),form=el("form");let csrf="",previewId="",enabled=false,busy=false,channelsById={};
const status=s=>{el("status").textContent=s};
const request=async(path,body)=>{const opts=body?{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf},body:JSON.stringify(body)}:{};
 const r=await fetch(path,opts);if(!r.ok){let e;try{e=(await r.json()).detail}catch{}throw Error(typeof e==="string"?e:"Request could not be completed");}return r.json()};
const base=()=>"/api/servers/"+encodeURIComponent(el("guild").value)+"/create-play";
function invalidate(){previewId="";el("publish").disabled=true;el("message").textContent="Review a fresh preview after changing any field.";el("publish-note").textContent="Preview required before publishing."}
const builder=BetTrackerPlayBuilder.init(form,{onChange:invalidate});
builder.submit.disabled=true;
function addOption(select,value,text){const opt=document.createElement("option");opt.value=value;opt.textContent=text;select.append(opt)}
async function channels(){invalidate();el("channel").replaceChildren();builder.submit.disabled=true;enabled=false;channelsById={};addOption(el("channel"),"","Select channel");builder.setRoles([]);if(!el("guild").value)return;
 try{const d=await request(base()+"/channels");enabled=d.publishing_enabled;for(const c of d.channels){addOption(el("channel"),c.id,"#"+c.name+" · "+c.capper);channelsById[c.id]=c.notification_roles||[]}status(d.channels.length?"":"No configured posting channel for your account.");if(d.channels.length===1){el("channel").selectedIndex=1;el("channel").dispatchEvent(new Event("change"))}}
 catch(e){status(e.message)}}
el("guild").addEventListener("change",channels);el("channel").addEventListener("change",()=>{invalidate();builder.submit.disabled=!el("channel").value;builder.setRoles(channelsById[el("channel").value]||[]);el("destination").textContent=el("channel").selectedOptions[0]?.textContent||""});
form.addEventListener("submit",async e=>{e.preventDefault();if(busy||!el("channel").value)return;let draft;try{draft=builder.normal()}catch(err){status(err.message);return}
 busy=true;builder.submit.disabled=true;invalidate();const guild=el("guild").value,channel=el("channel").value;const play={sport:draft.sport,date:draft.date,wager_category:({straight:"STRAIGHT",dfs:"DFS",parlay:"SPORTSBOOK_PARLAY"})[draft.type],legs:draft.structuredLegs,units:draft.units,odds:draft.price,platform:draft.platform,number:draft.number,slip_style:draft.slipStyle,writeup:draft.writeup,notify_role_ids:draft.roleIds};
 try{const d=await request(base()+"/preview",{channel_id:channel,play});if(guild!==el("guild").value||channel!==el("channel").value)return;previewId=d.preview_id;el("message").textContent=d.content;el("destination").textContent="#"+d.channel+" · "+d.capper;el("publish").disabled=!enabled;el("publish-note").textContent=enabled?"Ready when you are. No message has been sent.":"Preview only: Discord publishing is not connected.";status("Preview ready. Review every field before publishing.");}
 catch(e){status(e.message)}finally{busy=false;builder.submit.disabled=!el("channel").value}});
el("publish").addEventListener("click",async()=>{if(busy||!previewId||!enabled)return;busy=true;el("publish").disabled=true;builder.submit.disabled=true;try{const d=await request(base()+"/publish",{channel_id:el("channel").value,preview_id:previewId,confirmed:true});status("Posted and registered as pending · message "+d.message_id);el("publish-note").textContent="Published. Create a different play to continue.";previewId=""}
 catch(e){status(e.message);el("publish-note").textContent="Review the outcome before attempting anything again."}finally{busy=false;builder.submit.disabled=!el("channel").value}});
(async()=>{try{const me=await request("/api/me");csrf=me.csrf;el("connection").textContent="Signed in · "+me.name;const gg=await request("/api/servers");for(const g of gg.servers.filter(g=>g.configured))addOption(el("guild"),g.id,g.name);if(gg.servers.filter(g=>g.configured).length===1){el("guild").selectedIndex=1;await channels()}}
 catch(e){el("connection").textContent="Not connected";status("Sign in with Discord to create a play.");const a=document.createElement("a");a.href="/auth/start";a.textContent=" Sign in";el("status").append(a)}})();
