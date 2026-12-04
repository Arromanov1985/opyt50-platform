/* Explicit editorial approval; no timer, browser storage or automatic publication. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const root = '/api/admin/editorial-calendar';
  const state = {actor:null, data:null, selected:null, dirty:false, busy:false};
  const form = $('calendar-form');
  const fields = {article_slug:$('calendar-article'), topic:$('calendar-topic'),
                  lesson_ref:$('calendar-lesson'), event_slug:$('calendar-event')};
  function notice(message,error=false){
    const node=$('notice');node.textContent=message;
    node.className=error?'notice error':'notice';
  }
  async function api(path,method='GET',data){
    const headers={'X-Requested-With':'OPYT50','Content-Type':'application/json'};
    if(state.actor!==null)headers['X-Editorial-Actor']=String(state.actor);
    const response=await fetch(path,{method,headers,credentials:'same-origin',cache:'no-store',
      ...(data===undefined?{}:{body:JSON.stringify(data)})});
    let body={};try{body=await response.json();}catch{}
    if(!response.ok)throw new Error(typeof body.detail==='string'?body.detail:'Проверьте данные и повторите действие.');
    return body;
  }
  const row=()=>state.data?.days.find(day=>day.day===state.selected);
  const label=day=>new Intl.DateTimeFormat('ru-RU',{weekday:'short',day:'numeric',month:'short',timeZone:'UTC'}).format(new Date(day+'T12:00:00Z'));
  function updateButtons(){
    const day=row();
    $('calendar-save').disabled=state.busy||!day||!state.dirty;
    $('calendar-approve').disabled=state.busy||!day||state.dirty||!day.revision||day.state!=='draft'||day.unavailable||![day.article_slug,day.topic,day.lesson_ref,day.event_slug].some(Boolean);
    $('calendar-withdraw').disabled=state.busy||!day||state.dirty||day.state!=='approved';
    $('reload-calendar').disabled=state.busy;
    Object.values(fields).forEach(field=>field.disabled=state.busy);
    document.querySelectorAll('.calendar-day').forEach(button=>button.disabled=state.busy);
    $('edit-state').textContent=state.dirty?'Есть несохранённые изменения':day?.state==='approved'?'Одобрено':day?.revision?'Черновик':'Не заполнено';
  }
  function drawDays(){
    const container=$('calendar-days');container.replaceChildren();
    const approved=state.data.days.filter(day=>day.state==='approved'&&!day.unavailable).length;
    $('calendar-summary').textContent='Одобрено без недоступных материалов: '+approved+' из '+state.data.days.length;
    state.data.days.forEach(day=>{
      const button=document.createElement('button');button.type='button';
      button.className='btn calendar-day '+day.state+(day.unavailable?' warning':'');
      button.dataset.day=day.day;button.setAttribute('aria-pressed',String(day.day===state.selected));
      const title=document.createElement('strong');title.textContent=label(day.day);
      const status=document.createElement('small');status.textContent=day.unavailable?'Есть недоступные материалы':day.state==='approved'?'Одобрено':day.revision?'Черновик':'Не заполнено';
      button.append(title,status);button.addEventListener('click',()=>selectDay(day.day));container.append(button);
    });
  }
  function selectOptions(field,options,value,key,display){
    field.replaceChildren(new Option('Не выбрано',''));
    options.forEach(item=>field.add(new Option(display(item),item[key])));
    if(value&&!options.some(item=>item[key]===value))field.add(new Option('Недоступный материал — замените или очистите',value));
    field.value=value;
  }
  function showDay(){
    const day=row();if(!day){form.hidden=true;return;}
    form.hidden=false;$('edit-title').textContent='Подборка на '+day.day.split('-').reverse().join('.');
    selectOptions(fields.article_slug,state.data.articles,day.article_slug,'slug',item=>item.title);
    fields.topic.value=day.topic;
    selectOptions(fields.lesson_ref,state.data.lessons,day.lesson_ref,'ref',item=>item.course+' — '+item.title+' · '+item.minutes+' мин.');
    selectOptions(fields.event_slug,state.data.events.filter(item=>item.event_date>=day.day),day.event_slug,'slug',item=>item.event_date.split('-').reverse().join('.')+' · '+item.title);
    state.dirty=false;drawDays();updateButtons();
  }
  function selectDay(day){
    if(state.busy||day===state.selected)return;
    if(state.dirty&&!window.confirm('Перейти к другому дню? Несохранённые изменения будут потеряны.'))return;
    state.selected=day;showDay();
    $('edit-title').setAttribute('tabindex','-1');$('edit-title').focus();
  }
  async function refresh(force=false){
    if(state.busy)return;
    if(state.dirty&&!force&&!window.confirm('Обновить календарь и потерять несохранённые изменения?'))return;
    state.busy=true;updateButtons();
    try{
      const me=await api('/api/me');
      if(me.user?.role!=='admin'||(state.actor!==null&&state.actor!==me.user.id))throw new Error('Аккаунт изменился. Откройте редакцию заново.');
      state.actor=me.user.id;
      const data=await api(root);
      state.data=data;
      if(!data.days.some(day=>day.day===state.selected))state.selected=data.today;
      showDay();
    }finally{state.busy=false;updateButtons();}
  }
  function applySaved(saved){
    const index=state.data.days.findIndex(day=>day.day===saved.day);
    if(index>=0)state.data.days[index]={...saved,unavailable:false};
    state.dirty=false;showDay();
  }
  async function run(action){
    if(state.busy||!row())return;
    state.busy=true;updateButtons();
    try{
      const me=await api('/api/me');
      if(me.user?.role!=='admin'||me.user.id!==state.actor)throw new Error('Аккаунт изменился. Ваши правки остались в форме.');
      await action();
    }catch(error){notice(error.message,true);}
    finally{state.busy=false;updateButtons();}
  }
  form.addEventListener('input',()=>{state.dirty=true;updateButtons();});
  form.addEventListener('submit',event=>{
    event.preventDefault();if(!state.dirty)return;
    const data=Object.fromEntries(Object.entries(fields).map(([key,node])=>[key,node.value.trim()]));
    const day=row();if(!day)return;
    if(day.state==='approved'&&!window.confirm('Сохранить изменения и снять одобрение текущей подборки?'))return;
    void run(async()=>{
      const saved=await api(root+'/'+day.day,'PUT',{...data,expected_revision:day.revision});
      applySaved(saved.day);notice('Черновик сохранён. Для показа одобрите подборку.');
    });
  });
  function decide(action){
    const day=row();if(!day||state.dirty)return;
    if(!window.confirm(action==='approve'?'Одобрить показ выбранных материалов в этот день?':'Снять подборку с показа?'))return;
    void run(async()=>{
      const saved=await api(root+'/'+day.day+'/'+action,'POST',{expected_revision:day.revision});
      applySaved(saved.day);notice(action==='approve'?'Подборка одобрена. Показ — в выбранный день.':'Одобрение снято. Подборка стала черновиком.');
    });
  }
  $('calendar-approve').addEventListener('click',()=>decide('approve'));
  $('calendar-withdraw').addEventListener('click',()=>decide('withdraw'));
  $('reload-calendar').addEventListener('click',()=>refresh().catch(error=>notice(error.message,true)));
  window.addEventListener('beforeunload',event=>{if(state.dirty){event.preventDefault();event.returnValue='';}});
  refresh().catch(error=>notice(error.message,true));
})();
