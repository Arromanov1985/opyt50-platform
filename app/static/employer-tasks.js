/* Private employer task editor. No persisted browser drafts or public posts. */
'use strict';
(()=>{
  const $=selector=>document.querySelector(selector);
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const base='/api/community/employer-tasks', root=$('#task-workspace'), access=$('#task-access');
  const fields=['title','skills','problem','expected_result','meeting_format','commitment','city','terms'];
  const formats={online:'Онлайн',offline:'Лично',hybrid:'Смешанный'};
  const commitments={one_off:'Разовая задача',regular:'Регулярное участие',flexible:'По договорённости'};
  let actor=null, rows=[], editable=false, limit=30, editor=null, dirty=false, ready=false;
  let reviews={}, companyName='';
  const reviewLabels={pending:'На проверке',approved:'В каталоге',rejected:'Нужна доработка',hidden:'Скрыто модератором',withdrawn:'Отозвано',stale:'Нужна новая проверка'};
  let epoch=0, check=null, pending=null;
  const message=(text,error=false)=>{const node=$('#task-status');node.textContent=text;node.className=error?'notice error':'help';};
  async function api(path,method='GET',body,owner=actor){
    const headers={};
    if(path.startsWith(base)&&owner!==null)headers['X-Community-Actor']=String(owner);
    if(body!==undefined){headers['Content-Type']='application/json';headers['X-Requested-With']='OPYT50';}
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),20000);
    try{
      const response=await fetch(path,{method,headers,credentials:'same-origin',cache:'no-store',signal:controller.signal,
        ...(body===undefined?{}:{body:JSON.stringify(body)})});
      let data={};try{data=await response.json();}catch{}
      if(!response.ok){
        const detail=typeof data.detail==='string'?data.detail:
          Array.isArray(data.detail)?data.detail.map(x=>x.msg||'').join(' '):'Не удалось выполнить действие.';
        const e=new Error(detail);e.status=response.status;throw e;
      }
      return data;
    }catch(error){
      if(error.name==='AbortError'||error instanceof TypeError)throw new Error('Нет подтверждения от сервера. Обновите список или повторите сохранение с теми же данными.');
      throw error;
    }finally{clearTimeout(timer);}
  }
  async function currentUser(){
    try{return (await api('/api/me')).user??null;}
    catch(error){if(error.status!==401)throw error;return null;}
  }
  function isOwner(user,owner){
    return user?.role==='employer'&&user.id===owner;
  }
  function sessionChanged(){
    hidePrivate();clearOwner();
    message('Аккаунт изменился. Данные предыдущего аккаунта скрыты.');
    gate('Проверьте текущий аккаунт, чтобы продолжить.');
  }
  function hidePrivate(){
    ++epoch;check=null;ready=false;root.hidden=true;root.replaceChildren();access.replaceChildren();
  }
  function clearOwner(){
    actor=null;rows=[];editor=null;dirty=false;editable=false;pending=null;reviews={};companyName='';
  }
  function gate(text){
    root.hidden=true;root.replaceChildren();
    access.innerHTML='<section class="panel"><p>'+esc(text)+'</p><div class="actions"><a class="button primary" href="/#dashboard">Перейти в личный кабинет</a><button class="button secondary" type="button" id="task-retry">Проверить снова</button></div></section>';
    $('#task-retry').addEventListener('click',activate);
  }
  async function activate(){
    if(document.hidden)return;
    if(check)return check;
    const ticket=++epoch;
    ready=false;root.hidden=true;root.replaceChildren();access.replaceChildren();
    message('Проверяем доступ к черновикам…');
    const task=(async()=>{
      try{
        const user=await currentUser();
        if(ticket!==epoch||document.hidden)return;
        if(!user||user.role!=='employer'){
          clearOwner();message('Раздел доступен работодателям.');
          gate('Войдите в существующий аккаунт работодателя.');return;
        }
        if(actor!==user.id){clearOwner();actor=user.id;}
        const owner=actor;
        const data=await api(base,'GET',undefined,owner);
        if(ticket!==epoch||document.hidden)return;
        // The draft response can have been authorized before a shared cookie
        // changed in another visible window. Revalidate before any private DOM.
        const confirmed=await currentUser();
        if(ticket!==epoch||document.hidden)return;
        if(!isOwner(confirmed,owner)){sessionChanged();return;}
        if(!Array.isArray(data.tasks))throw new Error('Не удалось получить список задач.');
        rows=data.tasks;editable=data.can_edit===true;limit=data.limit;reviews=data.reviews||{};companyName=String(data.company_name||'');
        ready=true;message(editable?'Сохранённые задачи приватны до отдельной отправки и одобрения.':
          data.has_company?'Редактирование временно ограничено. Черновики доступны для чтения.':'Заполните профиль компании, чтобы создавать задачи.');
        draw();
      }catch(error){
        if(ticket!==epoch||document.hidden)return;
        if(error.status===401||error.status===403||error.status===409)clearOwner();
        message('Не удалось подтвердить доступ к черновикам.',true);
        gate('Данные скрыты. Проверьте аккаунт и подключение.');
      }
    })();
    check=task;task.finally(()=>{if(check===task)check=null;});
    return task;
  }
  function blank(){
    return {title:'',skills:'',problem:'',expected_result:'',meeting_format:'online',commitment:'one_off',city:'',terms:''};
  }
  function editFields(task){
    return Object.fromEntries(fields.map(field=>[field,task[field]||'']));
  }
  const input=(name,label,max,required=true)=>'<div class="field"><label for="task-'+name+'">'+label+'</label><input id="task-'+name+'" name="'+name+'" maxlength="'+max+'" value="'+esc(editor.values[name])+'"'+(required?' required':'')+'></div>';
  const area=(name,label,max,required=true)=>'<div class="field"><label for="task-'+name+'">'+label+'</label><textarea id="task-'+name+'" name="'+name+'" maxlength="'+max+'" rows="3"'+(required?' required':'')+'>'+esc(editor.values[name])+'</textarea></div>';
  function select(name,label,values){
    return '<div class="field"><label for="task-'+name+'">'+label+'</label><select id="task-'+name+'" name="'+name+'" required>'+Object.entries(values).map(([value,label])=>'<option value="'+value+'"'+(editor.values[name]===value?' selected':'')+'>'+esc(label)+'</option>').join('')+'</select></div>';
  }
  function reviewStatus(t){
    const r=reviews[t.id];
    return !r?'draft':r.task_version!==t.version||r.company_name!==companyName?'stale':r.status;
  }
  function card(t){
    const id=esc(t.id), archived=t.state==='archived',r=reviews[t.id],status=reviewStatus(t);
    const live=['pending','approved'].includes(status);
    const reviewAction=!archived&&editable&&!live?'<button class="button secondary compact" type="button" data-action="submit-review" data-id="'+id+'">Отправить на проверку</button>':'';
    const withdraw=r&&['pending','approved'].includes(r.status)?'<button class="button secondary compact" type="button" data-action="withdraw-review" data-id="'+id+'">Отозвать размещение</button>':'';
    return '<article class="panel task-card" data-task-id="'+id+'"><span class="tag">'+esc(archived?'В архиве':reviewLabels[status]||'Черновик')+'</span><h3>'+esc(t.title)+'</h3><p class="help">'+esc(formats[t.meeting_format]||'')+' · '+esc(commitments[t.commitment]||'')+'</p><p class="multiline">'+esc(t.expected_result)+'</p>'+
      (r?.reason&&status!=='stale'?'<p class="help">'+esc(r.reason)+'</p>':'')+
      '<details><summary>Все условия сохранённой задачи</summary><p><strong>Компания:</strong> '+esc(companyName)+'</p><p class="multiline"><strong>Навыки:</strong> '+esc(t.skills)+'</p><p class="multiline"><strong>Проблема:</strong> '+esc(t.problem)+'</p><p>Город: '+esc(t.city||'Не указан')+'</p><p class="multiline">Условия: '+esc(t.terms||'По договорённости')+'</p></details>'+
      '<div class="actions">'+(editable?(archived?'':'<button class="button primary compact" type="button" data-action="edit" data-id="'+id+'">Редактировать</button>')+'<button class="button secondary compact" type="button" data-action="'+(archived?'restore':'archive')+'" data-id="'+id+'">'+(archived?'Восстановить':'В архив')+'</button>':'')+reviewAction+withdraw+'</div></article>';
  }
  function draw(){
    if(!ready||document.hidden)return;
    root.hidden=false;
    const buttons='<div class="actions">'+(editable?'<button class="button primary" type="button" id="task-new"'+(rows.length>=limit?' disabled':'')+'>Новая задача</button>':'')+'<a class="button secondary" href="/community/task-interests">Предложения специалистов</a><button class="button secondary" type="button" id="task-refresh">Обновить список</button></div>';
    const form=editor&&editable?'<section class="panel task-editor"><h2>'+ (editor.id?'Редактирование задачи':'Новая задача')+'</h2><form id="task-form" class="profile-form">'+input('title','Название задачи *',140)+area('skills','Необходимые навыки *',400)+area('problem','Проблема или задача *',2000)+area('expected_result','Ожидаемый результат *',1200)+select('meeting_format','Формат',formats)+select('commitment','Тип участия',commitments)+input('city','Город (для личных и смешанных встреч)',80,false)+area('terms','Сроки и вознаграждение по договорённости',400,false)+'<p class="help">Сохранение не публикует задачу. Не указывайте контакты или персональные данные.</p><div class="actions"><button class="button primary" type="submit">Сохранить черновик</button><button class="button secondary" type="button" id="task-cancel">Отмена</button></div></form></section>':'<section class="panel task-editor"><h2>Конкретный результат вместо вакансии</h2><p>Выберите черновик или создайте задачу. Например, провести аудит процессов, обучить команду или разработать план продаж.</p><p class="help">Архивные задачи остаются в личном кабинете и могут быть восстановлены.</p></section>';
    root.innerHTML=buttons+'<p class="help">Задач: '+rows.length+' из '+limit+' (включая архив).</p><div class="task-layout"><div id="task-list">'+(rows.length?rows.map(card).join(''):'<section class="panel"><p>Пока нет черновиков.</p></section>')+'</div>'+form+'</div>';
    if(pending){root.querySelectorAll('button,input,textarea,select').forEach(node=>node.disabled=true);}
  }
  function discard(){
    return !dirty||window.confirm('Несохранённые изменения будут потеряны. Продолжить?');
  }
  function upsert(task){
    rows=[task,...rows.filter(row=>row.id!==task.id)].sort((a,b)=>b.updated_at.localeCompare(a.updated_at)||b.id.localeCompare(a.id));
  }
  async function mutate(path,method,body,kind){
    if(pending||!ready||(!editable&&kind!=='withdraw-review')||document.hidden)return;
    const owner=actor,ticket=epoch,token={};
    pending=token;draw();message('Сохраняем…');
    try{
      const data=await api(path,method,body,owner);
      if(ticket!==epoch||actor!==owner||document.hidden)return;
      const confirmed=await currentUser();
      if(ticket!==epoch||actor!==owner||document.hidden)return;
      if(!isOwner(confirmed,owner)){sessionChanged();return;}
      if(!data.task)throw new Error('Сервер не подтвердил сохранение. Обновите список.');
      upsert(data.task);
      if(data.review)reviews[data.task.id]=data.review;
      if(kind==='save'){editor=null;dirty=false;}
      if(kind==='archive'&&editor?.id===data.task.id){editor=null;dirty=false;}
      message(kind==='save'?'Редакция сохранена. Изменённый текст требует новой проверки.':kind==='archive'?'Задача перенесена в архив.':kind==='submit-review'?'Редакция отправлена на проверку.':kind==='withdraw-review'?'Размещение отозвано.':'Задача восстановлена.');
    }catch(error){
      if(ticket===epoch&&actor===owner&&!document.hidden){
        // Even an error may arrive after another window changed the session.
        // Do not redraw an old editor until the owner has been verified.
        try{
          const confirmed=await currentUser();
          if(ticket!==epoch||actor!==owner||document.hidden)return;
          if(!isOwner(confirmed,owner)){sessionChanged();return;}
          message(error.message,true);
        }catch{
          if(ticket!==epoch||actor!==owner||document.hidden)return;
          hidePrivate();message('Не удалось подтвердить аккаунт. Данные скрыты.',true);
          gate('Проверьте подключение и аккаунт.');
        }
      }
    }finally{
      if(pending===token){
        pending=null;
        if(ticket===epoch&&ready&&!document.hidden)draw();
        else if(actor===owner&&!document.hidden)activate();
      }
    }
  }
  root.addEventListener('input',event=>{
    if(editor&&event.target.form?.id==='task-form'&&fields.includes(event.target.name)){
      editor.values[event.target.name]=event.target.value;dirty=true;
    }
  });
  root.addEventListener('submit',event=>{
    if(event.target.id!=='task-form')return;event.preventDefault();
    if(!editor||!editable||pending)return;
    const values=Object.fromEntries(new FormData(event.target));editor.values=values;dirty=true;
    if(values.meeting_format!=='online'&&!values.city.trim()){message('Укажите город для личной или смешанной встречи.',true);return;}
    const path=editor.id?base+'/'+encodeURIComponent(editor.id):base;
    const payload={...values,...(editor.id?{expected_version:editor.version}:{client_key:editor.client_key})};
    mutate(path,editor.id?'PUT':'POST',payload,'save');
  });
  root.addEventListener('click',event=>{
    const button=event.target.closest('button');if(!button||button.disabled||pending)return;
    if(button.id==='task-refresh'){activate();return;}
    if(button.id==='task-new'){
      if(!editable||!discard())return;
      if(!window.crypto?.randomUUID){message('Браузер не поддерживает безопасное создание черновика.',true);return;}
      editor={id:null,client_key:crypto.randomUUID(),values:blank()};dirty=false;draw();$('#task-title')?.focus();return;
    }
    if(button.id==='task-cancel'){if(discard()){editor=null;dirty=false;draw();}return;}
    const task=rows.find(row=>row.id===button.dataset.id);if(!task)return;
    const reviewAction=button.dataset.action;
    if(reviewAction==='submit-review'||reviewAction==='withdraw-review'){
      const withdraw=reviewAction==='withdraw-review';
      if(!withdraw&&!editable)return;
      if(!withdraw&&editor?.id===task.id&&dirty){message('Сначала сохраните изменения задачи.',true);return;}
      const r=reviews[task.id], body={expected_version:task.version,expected_review_version:r?.version||0};
      const text=withdraw?'Отозвать отправленную редакцию? Она исчезнет из каталога и очереди проверки.':
        ['Отправить эту сохранённую редакцию на проверку? После одобрения она будет видна специалистам с опубликованным профилем.',
         'Компания: '+companyName,'Название: '+task.title,'Навыки: '+task.skills,'Проблема: '+task.problem,'Результат: '+task.expected_result,
         'Формат: '+formats[task.meeting_format],'Участие: '+commitments[task.commitment],'Город: '+(task.city||'Не указан'),'Условия: '+(task.terms||'По договорённости'),
         'Подтверждаю согласие на показ именно этой редакции после проверки.'].join('\n\n');
      if(!window.confirm(text))return;
      mutate(base+'/'+encodeURIComponent(task.id)+'/publication',withdraw?'DELETE':'POST',
        withdraw?body:{...body,company_name:companyName,publish_consent:true},reviewAction);
      return;
    }
    if(!editable)return;
    if(button.dataset.action==='edit'){
      if(!discard())return;editor={id:task.id,version:task.version,values:editFields(task)};dirty=false;draw();$('#task-title')?.focus();return;
    }
    const action=button.dataset.action;
    if(action==='archive'||action==='restore'){
      if(action==='archive'&&editor?.id===task.id&&!discard())return;
      mutate(base+'/'+encodeURIComponent(task.id)+'/state','PUT',
        {expected_version:task.version,state:action==='archive'?'archived':'draft'},action);
    }
  });
  const reading=$('#task-reading-mode'), applyReading=enabled=>{document.body.classList.toggle('comfortable-view',enabled);reading.setAttribute('aria-pressed',String(enabled));};
  try{applyReading(localStorage.getItem('stazhno-large-text')==='yes');}catch{applyReading(false);}
  reading.addEventListener('click',()=>{const enabled=reading.getAttribute('aria-pressed')!=='true';applyReading(enabled);try{localStorage.setItem('stazhno-large-text',enabled?'yes':'no');}catch{}});
  window.addEventListener('beforeunload',event=>{if(dirty||pending){event.preventDefault();event.returnValue='';}});
  window.addEventListener('pagehide',hidePrivate);
  document.addEventListener('visibilitychange',()=>{if(document.hidden){hidePrivate();message('Доступ проверим при возврате.');}else activate();});
  window.addEventListener('pageshow',event=>{if(event.persisted)activate();});
  window.addEventListener('focus',()=>{if(!document.hidden)activate();});
  activate();
})();
