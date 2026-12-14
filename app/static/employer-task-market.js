/* Protected read-only candidate catalogue and exact-revision moderator queue. */
'use strict';
(()=>{
  const $=selector=>document.querySelector(selector);
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const moderation=document.body.dataset.taskMarket==='moderation';
  const path=moderation?'/api/admin/community/employer-task-reviews':'/api/community/task-catalog';
  const role=moderation?'admin':'candidate',list=$('#market-list'),controls=$('#market-controls'),pager=$('#market-pager');
  const formats={online:'Онлайн',offline:'Лично',hybrid:'Смешанный'},terms={one_off:'Разово',regular:'Регулярно',flexible:'По договорённости'};
  const emptyFilters=()=>moderation?{status:'pending'}:{q:'',city:'',meeting_format:'',commitment:''};
  let epoch=0,actor=null,busy=false,entries=[],page=1,filters=emptyFilters();
  // Keep unsubmitted search text in this tab only, bound to the last verified
  // account. Applied filters stay separate so returning to a tab never submits
  // a half-written search or sends another account's query.
  let filterOwner=null,draftFilters={...filters};
  const message=(s,error=false)=>{const node=$('#market-status');node.textContent=s;node.className=error?'notice error':'help';};
  async function api(url,owner=null,method='GET',body){
    const headers={};
    if(owner!==null)headers['X-Community-Actor']=String(owner);
    if(body!==undefined){headers['Content-Type']='application/json';headers['X-Requested-With']='OPYT50';}
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    try{
      const response=await fetch(url,{method,headers,credentials:'same-origin',cache:'no-store',signal:controller.signal,
        ...(body===undefined?{}:{body:JSON.stringify(body)})});
      const data=await response.json();
      if(!response.ok){const e=new Error(typeof data.detail==='string'?data.detail:'Не удалось выполнить запрос.');e.status=response.status;throw e;}
      return data;
    }catch(error){
      if(error.name==='AbortError'||error instanceof TypeError)throw new Error('Нет подтверждения от сервера. Проверьте подключение и обновите список.');
      throw error;
    }finally{clearTimeout(timer);}
  }
  async function me(){
    try{return (await api('/api/me')).user??null;}catch(e){if(e.status===401)return null;throw e;}
  }
  const valid=(user,owner)=>user?.role===role&&user.id===owner;
  function clear(){
    ++epoch;entries=[];actor=null;busy=false;list.replaceChildren();pager.replaceChildren();list.setAttribute('aria-busy','false');
  }
  function rememberFilters(){
    const form=controls.querySelector('#market-filter');
    if(form&&filterOwner!==null)draftFilters=Object.fromEntries(new FormData(form));
  }
  function resetFilters(owner=null){
    filterOwner=owner;filters=emptyFilters();draftFilters={...filters};page=1;controls.replaceChildren();
  }
  function options(values,value,all=false){
    return (all?'<option value="">Любой</option>':'')+Object.entries(values).map(([k,v])=>'<option value="'+k+'"'+(k===value?' selected':'')+'>'+esc(v)+'</option>').join('');
  }
  function filterForm(){
    controls.innerHTML='<form class="panel feed-filter" id="market-filter" role="search">'+(moderation?
      '<div class="field"><label for="market-state">Очередь</label><select id="market-state" name="status">'+options({pending:'На проверке',approved:'В каталоге'},draftFilters.status)+'</select></div>':
      '<div class="field"><label for="market-q">Задача или компетенция</label><input id="market-q" name="q" maxlength="100" value="'+esc(draftFilters.q)+'"></div><div class="field"><label for="market-city">Город</label><input id="market-city" name="city" maxlength="80" value="'+esc(draftFilters.city)+'"></div><div class="field"><label for="market-format">Формат</label><select id="market-format" name="meeting_format">'+options(formats,draftFilters.meeting_format,true)+'</select></div><div class="field"><label for="market-term">Участие</label><select id="market-term" name="commitment">'+options(terms,draftFilters.commitment,true)+'</select></div>')+
      '<button type="submit" class="button primary">'+(moderation?'Обновить очередь':'Найти задачи')+'</button></form>';
  }
  function draw(data){
    list.innerHTML=entries.length?entries.map(t=>'<article class="panel task-card" data-market-task="'+esc(t.id)+'"><span class="tag">'+esc(t.company_name)+'</span><h2>'+esc(t.title)+'</h2><p class="help">'+esc(formats[t.meeting_format])+' · '+esc(terms[t.commitment])+(t.city?' · '+esc(t.city):'')+'</p><p class="multiline"><strong>Компетенции:</strong> '+esc(t.skills)+'</p><p class="multiline"><strong>Задача:</strong> '+esc(t.problem)+'</p><p class="multiline"><strong>Результат:</strong> '+esc(t.expected_result)+'</p><p class="multiline"><strong>Условия:</strong> '+esc(t.terms||'По договорённости')+'</p>'+
      (moderation?'<form class="profile-form market-decision" data-id="'+esc(t.id)+'"><p class="help">Редакция '+t.task_version+' · Проверка '+t.review_version+'</p><label for="reason-'+esc(t.id)+'">Причина отклонения или скрытия</label><textarea id="reason-'+esc(t.id)+'" name="reason" maxlength="500" rows="2"></textarea><div class="actions">'+(t.status==='pending'?'<button class="button primary" type="submit" value="approve">Одобрить эту редакцию</button><button class="button secondary" type="submit" value="reject">Вернуть на доработку</button>':'<button class="button danger" type="submit" value="hide">Скрыть задачу</button>')+'</div></form>':'<p class="help">Отклики будут доступны после подключения следующего этапа.</p>')+'</article>').join(''):'<p class="panel">По этим условиям задач пока нет.</p>';
    pager.innerHTML=(page>1?'<button type="button" class="button secondary" data-page="'+(page-1)+'">Назад</button>':'')+'<span class="help">Страница '+page+'</span>'+(data.has_more?'<button type="button" class="button secondary" data-page="'+(page+1)+'">Далее</button>':'');
  }
  async function load(){
    if(document.hidden)return;
    rememberFilters();
    clear();const ticket=epoch;busy=true;list.setAttribute('aria-busy','true');message('Проверяем доступ и загружаем задачи…');
    try{
      const user=await me();if(ticket!==epoch||document.hidden)return;
      if(!user||user.role!==role){resetFilters();message(moderation?'Раздел доступен модератору.':'Войдите в аккаунт участника с опубликованным профессиональным профилем.');return;}
      if(filterOwner!==user.id)resetFilters(user.id);
      const owner=user.id, params=new URLSearchParams({page:String(page)});
      for(const [key,value] of Object.entries(filters))if(value)params.set(key,value);
      const data=await api(path+'?'+params,owner);
      if(ticket!==epoch||document.hidden)return;
      const confirmed=await me();if(ticket!==epoch||document.hidden)return;
      if(!valid(confirmed,owner)){clear();resetFilters();message('Аккаунт изменился. Обновите страницу.',true);return;}
      if(!Array.isArray(data.tasks))throw new Error('Не удалось получить задачи.');
      actor=owner;entries=data.tasks;page=data.page;if(!controls.querySelector('#market-filter'))filterForm();draw(data);message(moderation?'Проверьте все условия до решения.':'Одобрение относится к содержанию задачи, а не к гарантии сотрудничества.');
    }catch(e){if(ticket===epoch&&!document.hidden){rememberFilters();if(e.status===401||e.status===409)resetFilters();list.replaceChildren();pager.replaceChildren();controls.innerHTML='<p><a href="/community/profile">Открыть профиль</a> · <button type="button" class="button secondary" id="market-retry">Повторить</button></p>';message(e.message||'Доступ не подтверждён.',true);}}
    finally{if(ticket===epoch){busy=false;list.setAttribute('aria-busy','false');}}
  }
  controls.addEventListener('submit',event=>{
    if(event.target.id!=='market-filter')return;event.preventDefault();
    draftFilters=Object.fromEntries(new FormData(event.target));filters={...draftFilters};page=1;load();
  });
  controls.addEventListener('click',event=>{if(event.target.id==='market-retry')load();});
  pager.addEventListener('click',event=>{const button=event.target.closest('[data-page]');if(button){page=Number(button.dataset.page);load();}});
  list.addEventListener('submit',async event=>{
    const form=event.target;if(!moderation||!form.matches('.market-decision'))return;event.preventDefault();
    if(busy||actor===null||document.hidden)return;
    const task=entries.find(t=>t.id===form.dataset.id),decision=event.submitter?.value;
    if(!task||!['approve','reject','hide'].includes(decision))return;
    const reason=form.elements.reason.value.trim();
    if(decision!=='approve'&&reason.length<3){message('Укажите причину для автора.',true);form.elements.reason.focus();return;}
    if(!window.confirm(decision==='approve'?'Подтверждаете проверку всех полей и одобрение именно этой редакции?':'Сохранить решение по этой редакции?'))return;
    const owner=actor,ticket=epoch;busy=true;list.querySelectorAll('button,textarea').forEach(el=>el.disabled=true);
    try{
      await api(path+'/'+encodeURIComponent(task.id),owner,'PATCH',{decision,reason,expected_version:task.task_version,expected_review_version:task.review_version});
      if(ticket!==epoch||document.hidden)return;
      await load();
    }catch(e){if(ticket===epoch&&!document.hidden){clear();message(e.message||'Не удалось подтвердить решение.',true);controls.innerHTML='<button id="market-retry" class="button secondary" type="button">Обновить очередь</button>';}}
    finally{if(ticket===epoch)busy=false;}
  });
  const reading=$('#market-reading-mode'), applyReading=value=>{document.body.classList.toggle('comfortable-view',value);reading.setAttribute('aria-pressed',String(value));};
  try{applyReading(localStorage.getItem('stazhno-large-text')==='yes');}catch{applyReading(false);}
  reading.addEventListener('click',()=>{const value=reading.getAttribute('aria-pressed')!=='true';applyReading(value);try{localStorage.setItem('stazhno-large-text',value?'yes':'no');}catch{}});
  function suspend(){rememberFilters();clear();controls.replaceChildren();message('При возврате проверим доступ.');}
  window.addEventListener('pagehide',suspend);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)suspend();else load();});
  window.addEventListener('pageshow',event=>{if(event.persisted)load();});
  window.addEventListener('focus',()=>{if(!document.hidden&&!busy)load();});
  load();
})();
