(function(global){
"use strict";
const catalog=[
 ["Sportsbooks",["FanDuel Sportsbook","Fanatics Sportsbook","DraftKings Sportsbook","Caesars Sportsbook","theScore Bet","Hard Rock Bet","BetMGM","bet365","BetRivers","Bally Bet","ESPN BET (historical)"]],
 ["DFS pick'em",["PrizePicks","Underdog Picks","Sleeper Player Picks","Betr Picks","Chalkboard Social Sports Picks","Dabble (US)","DraftKings Pick6","Boom Sports (Boom Fantasy)","ParlayPlay","Splash Sports QuickPicks","SmackTok","Hotstreak (historical)"]],
 ["Prediction markets",["Novig","ProphetX","Kalshi","Polymarket (US)","OG","FanDuel Predicts","DraftKings Predictions","Underdog Prediction Parlays"]],
 ["Social / sweeps",["Fliff","Onyx Odds","Thrillzz","Rebet","Courtside","Betr Social"]],
 ["Offshore books",["BetOnline","Bovada","MyBookie","BetWhale","Bookmaker.eu"]]
];
const icons={NBA:"🏀",NFL:"🏈",NCAAF:"🏈",NCAAB:"🏀",MLB:"⚾",NHL:"🏒",WNBA:"🏀",TENNIS:"🎾",SOCCER:"⚽",MIXED:"🍽️",UFC:"🥊",GOLF:"⛳",OTHER:"🎯"};
const fmt={straight:"Straight bet",dfs:"DFS slip",parlay:"Parlay"};
function e(tag,text,cls){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el}
function label(text,node){const l=e("label",text);l.append(node);return l}
function select(name,values,initial){const s=e("select");s.name=name;for(const [k,v] of values)s.append(new Option(v,k));if(initial)s.value=initial;return s}
function input(name,placeholder,value="",type="text"){const t=e("input");t.name=name;t.type=type;t.placeholder=placeholder;t.value=value;t.required=true;return t}
function init(form,{example=false,roles=[],onChange=()=>{}}={}){
 const date=new Intl.DateTimeFormat("en-CA",{timeZone:"America/New_York",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(new Date());const part=k=>date.find(x=>x.type===k).value;
 form.replaceChildren();const type=select("type",Object.entries(fmt),"straight"),sport=select("sport",Object.keys(icons).map(s=>[s,s==="OTHER"?"Other":s]),"NBA"),day=input("date","",""+part("year")+"-"+part("month")+"-"+part("day"),"date"),platform=e("select");platform.name="platform";platform.required=true;
 const top=e("div","","draft-grid");top.append(label("Wager type",type),label("Game date",day));form.append(top);
 const mid=e("div","","draft-grid");mid.append(label("Sport",sport),label("Platform / product",platform));form.append(mid);
 const legWrap=e("div","","builder-legs"),add=e("button","Add leg","builder-add");add.type="button";form.append(legWrap,add);
 const price=input("price","-110",example?"-110":"","text"),units=input("units","1","1","number");units.min=".001";units.max="100";units.step=".001";const priceLabel=label("American odds",price),pr=e("div","","draft-grid");pr.append(priceLabel,label("Units",units));form.append(pr);
 const style=select("slipStyle",[["","Standard"],["Power Play","Power Play"],["Flex Play","Flex Play"],["Other","Other"]],"");const styleLabel=label("Slip / payout format (optional)",style);form.append(styleLabel);
 const number=input("number","1","1","number");number.min="1";number.max="99";form.append(label("Post number",number));
 const desc=e("textarea");desc.name="writeup";desc.rows=4;desc.maxLength=850;desc.placeholder="Optional analysis";form.append(label("Writeup (optional)",desc));
 const rolesWrap=e("fieldset","","builder-roles");rolesWrap.append(e("legend","Notification roles (optional)"));const roleBox=e("div","","builder-role-options");rolesWrap.append(roleBox,e("p","Only explicitly selected, permitted roles. No @everyone or @here.","sample"));form.append(rolesWrap);
 function setRoles(newRoles){roleBox.replaceChildren();for(const role of newRoles){const name=typeof role==="string"?role:role.name,id=typeof role==="string"?role:role.id;const box=e("input");box.type="checkbox";box.name="notify";box.value=id;box.dataset.name=name;const l=e("label","","builder-role");l.append(box,e("span",name));roleBox.append(l)}rolesWrap.hidden=!newRoles.length;onChange()}
 setRoles(roles);
 const submit=e("button",example?"Preview test post":"Preview Discord post","accent");submit.type="submit";form.append(submit);
 function fillPlatforms(){const prior=platform.value;platform.replaceChildren(new Option("Choose platform / product",""));for(const [group,items] of catalog){if((type.value==="dfs")!==(group==="DFS pick'em"))continue;const g=e("optgroup");g.label=group;for(const item of items)g.append(new Option(item,item));platform.append(g)}if(prior&&[...platform.options].some(o=>o.value===prior))platform.value=prior;else platform.value=example?(type.value==="dfs"?"PrizePicks":"FanDuel Sportsbook"):"";}
 function addLeg(first=false){const box=e("section","","builder-leg");const header=e("div","","builder-leg-head");const name=e("strong","Selection");const remove=e("button","Remove","builder-remove");remove.type="button";header.append(name,remove);box.append(header);
 const kind=select("legKind",[["prop","Player prop"],["game","Game / team selection"]],"prop");const player=input("player","Player name",example&&first?"Demo Player":"");player.maxLength=100;const dir=select("direction",[["OVER","Over"],["UNDER","Under"],["YES","Yes"],["NO","No"]],"OVER"),line=input("line","24.5",example&&first?"24.5":"","number");line.min="0";line.max="9999";line.step=".001";const market=input("market","Points, assists…",example&&first?"Points":"");market.maxLength=80;const game=input("game","e.g. Team moneyline / total selection","");game.maxLength=150;const grid=e("div","","draft-grid");grid.append(label("Direction",dir),label("Line",line));const props=e("div","","builder-fields");props.append(label("Player",player),grid,label("Market",market));const gameBox=label("Selection details",game);box.append(label("Selection type",kind),props,gameBox);
 function kindUpdate(){const isGame=kind.value==="game";props.hidden=isGame;for(const k of [player,dir,line,market])k.disabled=isGame;gameBox.hidden=!isGame;game.disabled=!isGame;line.required=!["YES","NO"].includes(dir.value);line.disabled=isGame||!line.required;onChange()}
 kind.onchange=kindUpdate;dir.onchange=kindUpdate;remove.onclick=()=>{if(legWrap.children.length<=(type.value==="straight"?1:2))return;box.remove();renumber();onChange()};legWrap.append(box);kindUpdate();renumber()}
 function renumber(){const multi=type.value!=="straight";[...legWrap.children].forEach((box,i)=>{box.querySelector("strong").textContent=multi?"Leg "+(i+1):"Selection";box.querySelector("button").hidden=!multi||legWrap.children.length<=2});add.hidden=!multi;add.disabled=legWrap.children.length>=12}
 function mode(){const multi=type.value!=="straight";while(legWrap.children.length>(multi?12:1))legWrap.lastElementChild.remove();while(legWrap.children.length<(multi?2:1))addLeg(legWrap.children.length===0);fillPlatforms();priceLabel.firstChild.textContent=type.value==="dfs"?"Payout multiplier (e.g. 3x)":"American odds or payout multiplier";price.placeholder=type.value==="dfs"?"3x":"-110";if(example)price.value=type.value==="dfs"?"3x":"-110";styleLabel.hidden=type.value!=="dfs";style.disabled=type.value!=="dfs";renumber();onChange()}
 type.onchange=mode;add.onclick=()=>{if(legWrap.children.length<12){addLeg();onChange()}};form.addEventListener("input",onChange);form.addEventListener("change",onChange);mode();
 function normal(){
  const p=Object.fromEntries(new FormData(form)),u=Number(p.units),raw=(p.price||"").trim(),american=/^[+-]\d{3,5}$/.test(raw)&&Math.abs(Number(raw))>=100,mult=/^\d+(?:\.\d{1,3})?x$/i.test(raw)&&Number(raw.slice(0,-1))>1;
  if(!p.platform||!p.date||!Number.isFinite(u)||u<=0||u>100||!(american||mult)||p.type==="dfs"&&!mult)throw Error("Choose a platform, date, units and valid payout odds / multiplier.");
  const parts=p.date.split("-").map(Number),legs=[],structuredLegs=[];
  for(const box of legWrap.children){const get=n=>box.querySelector("[name="+n+"]").value.trim();let text;if(get("legKind")==="game"){text=get("game");if(p.type==="dfs")throw Error("DFS slips require player selections.");if(!text)throw Error("Enter a game selection.");structuredLegs.push({game:text});}else{const direction=get("direction"),ln=get("line"),player=get("player"),market=get("market");if(!player||!market||(!["YES","NO"].includes(direction)&&(!ln||!Number.isFinite(Number(ln))||Number(ln)<0)))throw Error("Complete every player selection.");text=player+" "+direction+(["YES","NO"].includes(direction)?"":" "+ln)+" "+market;structuredLegs.push({player,direction,line:["YES","NO"].includes(direction)?"":ln,market});}if(/<[@#]|@everyone|@here/i.test(text))throw Error("Do not enter mentions in player or market fields.");legs.push(text)}
  const writeup=p.writeup.trim();if(/<[@#]|@everyone|@here/i.test(writeup))throw Error("Select notification roles below instead of typing mentions.");const roleNodes=[...roleBox.querySelectorAll("input:checked")],roleNames=roleNodes.map(x=>x.dataset.name),roleIds=roleNodes.map(x=>x.value);
  const header=p.type==="straight"?p.sport+" Prop #"+p.number+" "+icons[p.sport]:p.type==="dfs"?p.platform+" "+p.sport+" "+(p.slipStyle||"Slip")+" "+raw:p.sport+" Parlay #"+p.number+" "+icons[p.sport];
  let content="**"+header+" ("+parts[1]+"/"+parts[2]+")**\n\n"+(p.type==="straight"?"**"+legs[0]+"**":legs.map(t=>"🍽️ "+t).join("\n"))+"\n\n***"+u+"u*** | "+raw+" "+p.platform+(writeup?"\n\n"+writeup:"")+(roleNames.length?"\n\n"+roleNames.join(" "):"");
  if(content.length>1900)throw Error("Please shorten the selections or writeup.");
  return {type:p.type,pick:legs.join(" · "),legs,units:u,price:raw,profitFactor:american?(Number(raw)>0?Number(raw)/100:100/Math.abs(Number(raw))):Number(raw.slice(0,-1))-1,platform:p.platform,content,roles:roleNames,roleIds,structuredLegs,number:p.number,slipStyle:p.slipStyle||"",writeup,sport:p.sport,date:p.date};
 }
 return {normal,setRoles,submit,reset:()=>{form.reset();type.value="straight";while(legWrap.children.length)legWrap.lastElementChild.remove();mode()}};
}
global.BetTrackerPlayBuilder={init,catalog,icons};
})(globalThis);
