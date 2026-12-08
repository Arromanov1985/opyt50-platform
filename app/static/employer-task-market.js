/* Private task catalogue, revision-bound moderation and mutual-interest history. */
'use strict';
(()=>{
  const $=selector=>document.querySelector(selector);
  const esc=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const mode=document.body.dataset.taskMarket;
  const moderation=mode==='moderation', interests=mode==='interests';
  const interestPath='/api/community/task-interests';
  const path=moderation?'/api/admin/community/employer-task-reviews':interests?interestPath:'/api/community/task-catalog';
  const list=$('#market-list'),controls=$('#market-controls'),pager=$('#market-pager');
  const formats={online:'Онлайн',offline:'Лично',hybrid:'Смешанный'};
  const terms={one_off:'Разово',regular:'Регулярно',flexible:'По договорённости'};
  const states={pending:'Ожидает решения компании',accepted:'Взаимный интерес',declined:'Компания отказала',cancelled:'Предложение отозвано'};
  const emptyFilters=()=>moderation?{status:'pending'}:interests?{status:''}:{q:'',city:'',meeting_format:'',commitment:''};
  const selectedTask=!moderation&&!interests?new URLSearchParams(location.search).get('task')||'':'';
  let epoch=0,actor=null,actorRole=null,busy=false,entries=[],page=1,filters=emptyFilters(),hasMore=false;
  // Search and proposal drafts remain only in this tab, bound to the verified
  // account. Never restore values after an account switch or send them on GET.
  let filterOwner=null,draftFilters={...filters},proposalDrafts=new Map(),expandedTask=null;
  const message=(text,error=false)=>{
    const node=$('#market-status');node.textContent=text;node.className=error?'notice error':'help';
  };
  async function api(url,owner=null,method='GET',body){
    const headers={};
    if(owner!==null)headers['X-Community-Actor']=String(owner);
    if(body!==undefined){headers['Content-Type']='application/json';headers['X-Requested-With']='OPYT50';}
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    try{
      const response=await fetch(url,{method,headers,credentials:'same-origin',cache:'no-store',signal:controller.signal,
        ...(body===undefined?{}:{body:JSON.stringify(body)})});
      let data={};try{data=await response.json();}catch{}
      if(!response.ok){
        const error=new Error(typeof data.detail==='string'?data.detail:
          response.status===422?'Проверьте текст предложения и согласие. Не указывайте контакты.':'Не удалось выполнить запрос.');
        error.status=response.status;throw error;
      }
      return data;
    }catch(error){
      if(error.name==='AbortError'||error instanceof TypeError){
        throw new Error('Нет подтверждения от сервера. Проверьте подключение и обновите список.');
      }
      throw error;
    }finally{clearTimeout(timer);}
  }
  async function me(){
    try{return (await api('/api/me')).user??null;}catch(error){if(error.status===401)return null;throw error;}
  }
  const allowed=user=>user&&(moderation?user.role==='admin':interests?['candidate','employer'].includes(user.role):user.role==='candidate');
  const valid=(user,owner)=>allowed(user)&&user.id===owner;
  function clear(){
    ++epoch;entries=[];actor=null;actorRole=null;busy=false;
    list.replaceChildren();pager.replaceChildren();list.setAttribute('aria-busy','false');
    $('#market-role-links')?.replaceChildren();
    if(interests&&$('#market-heading'))$('#market-heading').textContent='Предложения по задачам';
  }
  function remember(){
    const form=controls.querySelector('#market-filter');
    if(form&&filterOwner!==null)draftFilters=Object.fromEntries(
      Object.keys(emptyFilters()).map(key=>[key,form.elements[key]?.value||'']));
    list.querySelectorAll('.task-interest-form[data-task-id]').forEach(form=>{
      if(filterOwner!==null)proposalDrafts.set(form.dataset.taskId,{
        note:form.elements.note.value,
        consent:form.elements.discussion_consent.checked,
        taskVersion:Number(form.dataset.taskVersion),
        reviewVersion:Number(form.dataset.reviewVersion)
      });
    });
  }
  function resetOwner(owner=null){
    filterOwner=owner;filters=emptyFilters();draftFilters={...filters};page=1;
    proposalDrafts.clear();expandedTask=null;controls.replaceChildren();
  }
  function options(values,value,all=false){
    return (all?'<option value="">Все</option>':'')+Object.entries(values).map(([key,label])=>
      '<option value="'+key+'"'+(key===value?' selected':'')+'>'+esc(label)+'</option>').join('');
  }
  function filterForm(){
    const fields=moderation?
      '<div class="field"><label for="market-state">Очередь</label><select id="market-state" name="status">'+options({pending:'На проверке',approved:'В каталоге'},draftFilters.status)+'</select></div>':
      interests?
      '<div class="field"><label for="market-state">Состояние предложения</label><select id="market-state" name="status">'+options(states,draftFilters.status,true)+'</select></div>':
      '<div class="field"><label for="market-q">Задача или компетенция</label><input id="market-q" name="q" maxlength="100" value="'+esc(draftFilters.q)+'"></div>'+
      '<div class="field"><label for="market-city">Город</label><input id="market-city" name="city" maxlength="80" value="'+esc(draftFilters.city)+'"></div>'+
      '<div class="field"><label for="market-format">Формат</label><select id="market-format" name="meeting_format">'+options(formats,draftFilters.meeting_format,true)+'</select></div>'+
      '<div class="field"><label for="market-term">Участие</label><select id="market-term" name="commitment">'+options(terms,draftFilters.commitment,true)+'</select></div>';
    controls.innerHTML=(selectedTask?'<p class="help">Показана выбранная задача. <a href="/community/task-catalog">Посмотреть все задачи</a></p>':'')+
      '<form class="panel feed-filter" id="market-filter" role="search">'+fields+
      '<button type="submit" class="button primary">'+(moderation?'Обновить очередь':interests?'Показать предложения':'Найти задачи')+'</button></form>'+
      (!moderation?'<p><a href="'+(interests?(actorRole==='employer'?'/community/employer-tasks':'/community/task-catalog'):'/community/task-interests')+'">'+
        (interests?(actorRole==='employer'?'Мои задачи компании':'Найти задачу для своего опыта'):'Мои предложения и ответы компаний')+'</a></p>':'');
  }
  function proposalForm(task){
    const id=esc(task.id),saved=proposalDrafts.get(task.id);
    // A changed revision requires a new explicit consent; retain only the note.
    const consent=saved?.consent&&saved.taskVersion===task.task_version&&saved.reviewVersion===task.review_version;
    return '<form class="profile-form task-interest-form" data-task-id="'+id+'" data-task-version="'+task.task_version+'" data-review-version="'+task.review_version+'">'+
      '<div class="field"><label for="proposal-'+id+'">Чем вы можете помочь? (необязательно)</label>'+
      '<textarea id="proposal-'+id+'" name="note" rows="3" maxlength="500" placeholder="Например, помогу описать процессы и подготовить план изменений.">'+esc(saved?.note||'')+'</textarea>'+
      '<small>До 500 символов. Не добавляйте телефоны, email и закрытые документы.</small></div>'+
      '<label class="consent-label"><input type="checkbox" name="discussion_consent"'+(consent?' checked':'')+'>'+
      '<span>Передать компании мой опубликованный профиль и это предложение. После принятия я согласен на переписку внутри СТАЖНО.</span></label>'+
      '<p class="help">Контакты из аккаунта остаются скрыты. Отправка предложения не означает выполнение задачи или оплату.</p>'+
      '<div class="actions"><button type="submit" class="button primary">Отправить предложение</button>'+
      '<button type="button" class="button secondary" data-close-proposal="'+id+'">Отмена</button></div></form>';
  }
  function candidateAction(task){
    const interest=task.interest;
    if(interest){
      return '<p class="tag">'+esc(states[interest.status]||'Предложение сохранено')+'</p>'+
        '<p><a class="button secondary" href="/community/task-interests">Посмотреть предложение и следующий шаг</a></p>';
    }
    return expandedTask===task.id?proposalForm(task):
      '<button type="button" class="button primary" data-open-proposal="'+esc(task.id)+'">Предложить свой опыт</button>';
  }
  function taskCard(task){
    return '<article class="panel task-card" data-market-task="'+esc(task.id)+'"><span class="tag">'+esc(task.company_name)+'</span><h2>'+esc(task.title)+'</h2>'+
      '<p class="help">'+esc(formats[task.meeting_format])+' · '+esc(terms[task.commitment])+(task.city?' · '+esc(task.city):'')+'</p>'+
      '<p class="multiline"><strong>Компетенции:</strong> '+esc(task.skills)+'</p>'+
      '<p class="multiline"><strong>Задача:</strong> '+esc(task.problem)+'</p>'+
      '<p class="multiline"><strong>Результат:</strong> '+esc(task.expected_result)+'</p>'+
      '<p class="multiline"><strong>Условия:</strong> '+esc(task.terms||'По договорённости')+'</p>'+
      (moderation?'<form class="profile-form market-decision" data-id="'+esc(task.id)+'"><p class="help">Редакция '+task.task_version+' · Проверка '+task.review_version+'</p>'+
        '<label for="reason-'+esc(task.id)+'">Причина отклонения или скрытия</label><textarea id="reason-'+esc(task.id)+'" name="reason" maxlength="500" rows="2"></textarea>'+
        '<div class="actions">'+(task.status==='pending'?'<button class="button primary" type="submit" value="approve">Одобрить эту редакцию</button><button class="button secondary" type="submit" value="reject">Вернуть на доработку</button>':
          '<button class="button danger" type="submit" value="hide">Скрыть задачу</button>')+'</div></form>':candidateAction(task))+'</article>';
  }
  function interestCard(interest){
    const id=esc(interest.id),task=interest.task,peer=interest.counterpart||{};
    const name=peer.public_name||peer.company_name||(actorRole==='employer'?'Специалист':'Компания');
    const peerLink=peer.public_id?'<a href="/people/'+encodeURIComponent(peer.public_id)+'">'+esc(name)+'</a>':esc(name);
    let next='';
    if(interest.can_respond||interest.can_decline){
      next='<form class="profile-form interest-decision" data-id="'+id+'">'+(interest.can_respond?
        '<label class="consent-label"><input type="checkbox" name="discussion_consent"><span>Готов обсудить эту задачу со специалистом в переписке на СТАЖНО.</span></label>':'')+
        '<div class="actions">'+(interest.can_respond?'<button type="submit" class="button primary" value="accept">Принять предложение</button>':'')+
        (interest.can_decline?'<button type="submit" class="button secondary" value="decline">Отклонить</button>':'')+'</div></form>';
    }
    if(interest.can_message&&interest.connection_id){
      next+='<p><a class="button primary" href="/community/connections?thread='+encodeURIComponent(interest.connection_id)+'">Обсудить задачу</a></p>'+
        '<p class="help">Договоритесь об условиях в разговоре. Взаимный интерес не подтверждает выполнение проекта.</p>';
    }else if(interest.status==='accepted'&&interest.connection_status==='pending'&&interest.connection_id){
      next+='<p>Между вами уже есть отдельный запрос знакомства. Он ожидает своего решения.</p>'+
        '<a class="button secondary" href="/community/connections?thread='+encodeURIComponent(interest.connection_id)+'">Посмотреть запрос знакомства</a>';
    }else if(interest.status==='accepted'){
      next+='<p class="help">Взаимный интерес сохранён. Доступ к разговору сейчас ограничен; ранее завершённое знакомство не возобновляется автоматически.</p>';
    }else if(interest.status==='pending'&&actorRole==='candidate'&&interest.available){
      next+='<p class="help">Предложение отправлено. Следующий шаг — решение компании; ответ появится здесь.</p>';
    }
    if(interest.can_cancel)next+='<p><button type="button" class="button secondary" data-cancel-interest="'+id+'">Отозвать предложение</button></p>';
    return '<article class="panel task-card interest-card" data-interest-id="'+id+'"><span class="tag">'+esc(states[interest.status]||'Состояние уточняется')+'</span>'+
      '<h2>'+esc(task?.title||'Задача сейчас недоступна')+'</h2>'+
      '<p>'+peerLink+'</p>'+(peer.headline?'<p class="help">'+esc(peer.headline)+'</p>':'')+
      (task?.expected_result?'<p class="multiline"><strong>Ожидаемый результат:</strong> '+esc(task.expected_result)+'</p>':'')+
      (interest.note?'<p class="multiline"><strong>Предложение специалиста:</strong> '+esc(interest.note)+'</p>':'')+
      (!interest.available?'<p class="help">Условия или доступ изменились. Старое предложение нельзя принять как согласие на новую редакцию.</p>':'')+
      (task&&actorRole==='candidate'?'<p><a href="/community/task-catalog?task='+encodeURIComponent(interest.task_id)+'">Посмотреть текущие условия задачи</a></p>':'')+
      next+'</article>';
  }
  function draw(){
    const filteredHistory=interests&&Boolean(filters.status);
    list.innerHTML=entries.length?entries.map(interests?interestCard:taskCard).join(''):
      '<section class="panel"><h2>'+(filteredHistory?'В выбранном состоянии предложений нет':interests?'Предложений пока нет':selectedTask?'Задача сейчас недоступна':'По этим условиям задач пока нет.')+'</h2><p>'+
      (filteredHistory?'Выберите другое состояние или покажите все предложения.':interests?(actorRole==='employer'?'После одобрения задачи специалисты смогут предложить свой опыт.':'Выберите задачу и предложите компании свой опыт.'):
        selectedTask?'Автор мог изменить или отозвать задачу. Посмотрите другие предложения.':'Попробуйте другие навыки, город или формат.')+'</p>'+
      (filteredHistory?'<button type="button" class="button secondary" data-all-interests>Показать все предложения</button>':interests?'<a href="'+(actorRole==='employer'?'/community/employer-tasks':'/community/task-catalog')+'">'+(actorRole==='employer'?'Открыть задачи компании':'Найти задачу')+'</a>':'')+'</section>';
    pager.innerHTML=(page>1?'<button type="button" class="button secondary" data-page="'+(page-1)+'">Назад</button>':'')+
      '<span class="help">Страница '+page+'</span>'+(hasMore?'<button type="button" class="button secondary" data-page="'+(page+1)+'">Далее</button>':'');
  }
  function errorControls(){
    controls.innerHTML='<p><a href="'+(interests?'/#dashboard':'/community/profile')+'">'+(interests?'Мой кабинет':'Открыть профиль')+
      '</a> · <button type="button" class="button secondary" id="market-retry">Обновить список</button></p>';
  }
  async function load(successText=''){
    if(document.hidden)return;
    remember();clear();controls.replaceChildren();const ticket=epoch;busy=true;list.setAttribute('aria-busy','true');message('Проверяем доступ и загружаем данные…');
    try{
      const user=await me();if(ticket!==epoch||document.hidden)return false;
      if(!allowed(user)){
        resetOwner();errorControls();
        message(moderation?'Раздел доступен модератору.':interests?'Войдите в личный аккаунт или аккаунт работодателя.':'Войдите в аккаунт участника с опубликованным профессиональным профилем.');
        return false;
      }
      if(filterOwner!==user.id)resetOwner(user.id);
      const owner=user.id,params=new URLSearchParams({page:String(page)});
      for(const [key,value] of Object.entries(filters))if(value)params.set(key,value);
      if(selectedTask)params.set('task',selectedTask);
      const data=await api(path+'?'+params,owner);
      if(ticket!==epoch||document.hidden)return false;
      const confirmed=await me();if(ticket!==epoch||document.hidden)return false;
      if(!valid(confirmed,owner)){clear();resetOwner();errorControls();message('Аккаунт изменился. Обновите страницу.',true);return false;}
      const items=interests?data.interests:data.tasks;
      if(!Array.isArray(items))throw new Error('Не удалось получить данные.');
      actor=owner;actorRole=user.role;entries=items;page=data.page||1;hasMore=data.has_more===true;
      if(interests){
        if($('#market-heading'))$('#market-heading').textContent=actorRole==='employer'?'Предложения специалистов':'Мои предложения по задачам';
        const roleLinks=$('#market-role-links');
        if(roleLinks){
          const link=document.createElement('a');
          link.href=actorRole==='employer'?'/community/employer-tasks':'/community/task-catalog';
          link.textContent=actorRole==='employer'?'Мои задачи компании':'Задачи компаний';
          roleLinks.replaceChildren(link);
        }
      }
      if(!controls.querySelector('#market-filter'))filterForm();
      draw();message(successText||(moderation?'Проверьте все условия до решения.':interests?'Проверяйте статус и выбирайте следующий шаг.':'Одобрение относится к содержанию задачи, а не к гарантии сотрудничества.'));
      return true;
    }catch(error){
      if(ticket===epoch&&!document.hidden){
        remember();if(error.status===401||error.status===409)resetOwner();
        list.replaceChildren();pager.replaceChildren();errorControls();message(error.message||'Доступ не подтверждён.',true);
      }
      return false;
    }finally{if(ticket===epoch){
      busy=false;list.setAttribute('aria-busy','false');
      controls.querySelectorAll('button,input,select').forEach(node=>node.disabled=false);
    }}
  }
  async function mutate(url,method,body,successText,proposalId=null){
    if(busy||actor===null||document.hidden)return;
    remember();const owner=actor,ticket=epoch;busy=true;
    document.querySelectorAll('#market-list button,#market-list input,#market-list textarea,#market-controls button,#market-controls input,#market-controls select,#market-pager button').forEach(node=>node.disabled=true);
    message('Сохраняем решение…');
    try{
      const before=await me();if(ticket!==epoch||document.hidden)return;
      if(!valid(before,owner)){clear();resetOwner();errorControls();message('Аккаунт изменился. Действие не отправлено.',true);return;}
      await api(url,owner,method,body);
      if(ticket!==epoch||document.hidden)return;
      const confirmed=await me();if(ticket!==epoch||document.hidden)return;
      if(!valid(confirmed,owner)){clear();resetOwner();errorControls();message('Аккаунт изменился. Данные скрыты.',true);return;}
      if(proposalId){proposalDrafts.delete(proposalId);expandedTask=null;list.replaceChildren();}
      await load(successText);
    }catch(error){
      if(ticket!==epoch||document.hidden)return;
      try{
        const confirmed=await me();if(ticket!==epoch||document.hidden)return;
        if(!valid(confirmed,owner)){clear();resetOwner();errorControls();message('Аккаунт изменился. Данные скрыты.',true);return;}
        if(error.status===409||error.status===403||error.status===404){
          await load();
          message(error.message+' Обновите условия перед новым решением.',true);
        }else{
          // Preserve user-entered text only for the same confirmed account.
          // An uncertain POST is never retried automatically.
          draw();message(error.message+(proposalId?' Перед повторной отправкой проверьте «Мои предложения».':''),true);
        }
      }catch{
        if(ticket===epoch){clear();controls.replaceChildren();errorControls();message('Не удалось подтвердить аккаунт. Данные скрыты.',true);}
      }
    }finally{
      if(ticket===epoch){
        busy=false;
        document.querySelectorAll('#market-list button,#market-list input,#market-list textarea,#market-controls button,#market-controls input,#market-controls select,#market-pager button').forEach(node=>node.disabled=false);
      }
    }
  }
  controls.addEventListener('submit',event=>{
    if(event.target.id!=='market-filter')return;event.preventDefault();if(busy)return;
    remember();draftFilters=Object.fromEntries(new FormData(event.target));filters={...draftFilters};page=1;load();
  });
  controls.addEventListener('click',event=>{if(event.target.id==='market-retry'&&!busy)load();});
  pager.addEventListener('click',event=>{
    const button=event.target.closest('[data-page]');if(button&&!busy){page=Number(button.dataset.page);load();}
  });
  list.addEventListener('input',event=>{if(event.target.closest('.task-interest-form'))remember();});
  list.addEventListener('click',event=>{
    const button=event.target.closest('button');if(!button||busy||actor===null)return;
    if(button.hasAttribute('data-all-interests')){
      const state=controls.querySelector('#market-state');if(state)state.value='';
      filters.status='';draftFilters.status='';page=1;load();return;
    }
    if(button.dataset.openProposal){
      remember();expandedTask=button.dataset.openProposal;draw();list.querySelector('.task-interest-form textarea')?.focus();return;
    }
    if(button.dataset.closeProposal){remember();expandedTask=null;draw();return;}
    if(button.dataset.cancelInterest){
      const interest=entries.find(item=>item.id===button.dataset.cancelInterest);if(!interest?.can_cancel)return;
      if(!window.confirm('Отозвать предложение по задаче? Уже согласованная переписка остаётся в «Моих связях», где её можно заблокировать.'))return;
      mutate(interestPath+'/'+encodeURIComponent(interest.id)+'/cancel','POST',{expected_version:interest.version},'Предложение отозвано.');
    }
  });
  list.addEventListener('submit',event=>{
    const form=event.target;event.preventDefault();
    if(busy||actor===null||document.hidden)return;
    if(form.matches('.task-interest-form')){
      const task=entries.find(item=>item.id===form.dataset.taskId);if(!task)return;
      if(!form.elements.discussion_consent.checked){message('Подтвердите передачу предложения компании и согласие на разговор.',true);form.elements.discussion_consent.focus();return;}
      mutate('/api/community/task-catalog/'+encodeURIComponent(task.id)+'/interest','POST',{
        expected_version:task.task_version,expected_review_version:task.review_version,
        note:form.elements.note.value.trim(),discussion_consent:true
      },'Предложение отправлено. Ответ компании появится в «Моих предложениях».',task.id);
      return;
    }
    if(form.matches('.interest-decision')){
      const interest=entries.find(item=>item.id===form.dataset.id),decision=event.submitter?.value;
      if(!interest||!['accept','decline'].includes(decision))return;
      if(decision==='accept'&&!form.elements.discussion_consent?.checked){
        message('Подтвердите готовность обсудить задачу со специалистом.',true);form.elements.discussion_consent?.focus();return;
      }
      mutate(interestPath+'/'+encodeURIComponent(interest.id)+'/respond','POST',{
        expected_version:interest.version,decision,discussion_consent:decision==='accept'
      },decision==='accept'?'Взаимный интерес подтверждён. Ниже указан следующий шаг.':'Предложение отклонено.');
      return;
    }
    if(!moderation||!form.matches('.market-decision'))return;
    const task=entries.find(item=>item.id===form.dataset.id),decision=event.submitter?.value;
    if(!task||!['approve','reject','hide'].includes(decision))return;
    const reason=form.elements.reason.value.trim();
    if(decision!=='approve'&&reason.length<3){message('Укажите причину для автора.',true);form.elements.reason.focus();return;}
    if(!window.confirm(decision==='approve'?'Подтверждаете проверку всех полей и одобрение именно этой редакции?':'Сохранить решение по этой редакции?'))return;
    mutate(path+'/'+encodeURIComponent(task.id),'PATCH',{
      decision,reason,expected_version:task.task_version,expected_review_version:task.review_version
    },'Решение сохранено.');
  });
  const reading=$('#market-reading-mode'),applyReading=value=>{
    document.body.classList.toggle('comfortable-view',value);reading.setAttribute('aria-pressed',String(value));
  };
  try{applyReading(localStorage.getItem('stazhno-large-text')==='yes');}catch{applyReading(false);}
  reading.addEventListener('click',()=>{
    const value=reading.getAttribute('aria-pressed')!=='true';applyReading(value);
    try{localStorage.setItem('stazhno-large-text',value?'yes':'no');}catch{}
  });
  function suspend(){remember();clear();controls.replaceChildren();message('При возврате проверим доступ.');}
  window.addEventListener('pagehide',suspend);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)suspend();else load();});
  window.addEventListener('pageshow',event=>{if(event.persisted)load();});
  window.addEventListener('focus',()=>{if(!document.hidden&&!busy)load();});
  load();
})();
