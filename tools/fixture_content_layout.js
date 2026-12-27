/* Local-only deterministic bridge fixtures. No SDO login, file dialog, real names or requests. */
async () => {
  const title='Информационные технологии в профессиональной деятельности',
        token='Профессиональноориентированная'.repeat(4),
        url='https://sdo.i-spo.ru', link=id=>url+'/course/view.php?id='+id,
        plan=[{title,teacher:'Тестовый преподаватель',hours:42,control:'Дифференцированный зачёт',url:link(1)},
          {title:token,url:link(2),teacher:'Преподаватель с двойной фамилией',hours:72,control:'Экзамен'}],
        pr=[{id:'1',label:'40.02.04 Юриспруденция · '+title,active:true}],
        person={id:'88',name:'Куратор программы',unread:0},
        node=(tag,...children)=>({tag,attrs:{},children}),p=t=>node('p',t),
        table={tag:'table',attrs:{class:'schedule-grid'},children:[node('tbody',...Array.from({length:6},(_,r)=>
           node('tr',...Array.from({length:18},(_,c)=>node(r?'td':'th',c?'Неделя '+c:'Дисциплина')))))]},
        notes=[{id:0,title:'Новое уведомление: '+token,body:'Обновлён учебный план.\n'+token,read:true}],
        quiz={token:'dummy',upload:false,buttons:['Закончить попытку'],groups:Array.from({length:12},(_,i)=>({
          question:true,content:p('Вопрос '+(i+1)+'. Выберите правильный ответ.'),widgets:[
            {kind:'select',name:'q'+i,label:'Выберите направление обучения',value:'1',options:[{label:'Информационные системы в профессиональной деятельности: '+token,value:'1'}]},
            {kind:'text',name:'r'+i,label:'Обоснуйте ответ',value:'',options:[]},
          ]}))};
  const topics=[{kind:'раздел',title:'Программа дисциплины: '+token},{kind:'page',title:'Материалы курса: '+token,url:link(1),completed:true},{kind:'quiz',title:'Итоговая аттестация',url:link(2),completed:false}];
  const profiles=[{label:'Персональный учебный ключ подключённого профиля',id:'8',mode:'gemini'}];
  const payloads={profile:{identity:{name:'Тестовый профиль'},fields:[{label:'Учебная программа',value:title},{label:'Электронная почта',value:token+'@example.invalid'}],programs:pr},
     schedule:{title:'Учебный график',blocks:[table]},
     grades:{title:'Зачётная книжка',blocks:[table]},
     library:{title:'Вебинары',items:[{title:token,date:'22 декабря',author:'Колледж',url:link(6)}],more:true},
     webinars:{title:'Вебинары',month:'Декабрь 2026 года',controls:[],events:[]},
     calendar_day:{events:[]},news:{title:'Новости',blocks:[p(token)]},documents:{title:'Документы и платежи',blocks:[p(token)]}};
  plan.forEach(row=>Object.assign(row,{semester:'3',program:'1',status:'active',accessible:true}));
  window.pywebview={api:new Proxy({
    load_home_cache:async()=>({}),save_home_cache:async()=>({}),programs:async()=>({ok:true,data:pr}),
    course_progress:async()=>({ok:true,data:{completed:2,total:5}}),curriculum:async()=>({ok:true,complete:true,items:plan}),
    student_section:async s=>({ok:true,data:payloads[s]||{blocks:[]}}),conversations:async()=>({ok:true,items:[person,{id:'89',name:token},...Array.from({length:36},(_,i)=>({id:900+i,name:'Группа '+(i+1)}))]}),
    conversation_messages:async()=>({ok:true,items:[{mine:false,text:'Добрый день! Высылаю материалы занятия.'},{mine:true,text:token}]}),
    mark_conversation_read:async()=>({ok:true}),study_ai_settings:async()=>({ok:true,profiles,active:''}),
    document_pick:async()=>({ok:true,file:{name:token+'.pdf',path:'/home/test/Учебные материалы/'+token+'.pdf',size:161080}}),
    log_event:async()=>null, dashboard_panel:async p=>({ok:true,data:{[p==='calendar'?'events':p]:p==='notifications'?notes:[]}}),
  },{get:(obj,k)=>obj[k]||(()=>Promise.resolve({ok:false,error:'Только локальные данные'}))})};
  await signedIn({username:'fixture',data:{courses:plan,profile:{name:'Демо'},events:[],deadlines:[],notifications:notes}});
  $('app-version').textContent='__APP_VERSION__';$('log-path').textContent='/home/test/Документы/'+token+'.log';
  window.loadContentScene=async name=>{
    for(const d of document.querySelectorAll('dialog[open]')) d.close();
    if(quizSession || parkedQuiz){ quizSession=parkedQuiz=null; updateQuizBanner(); }
    const reader=(suffix,forms,blocks=[])=>{const reading={title,url:url+suffix,section:'material',returnPage:'courses'};showPage('reader');syncCourseReference(null);readerHistory.splice(0,readerHistory.length,reading);paintReader({title,blocks,forms,url:reading.url},reading);};
    if(name==='courses') showPage('courses');
    if(name==='curriculum'){ showPage('curriculum');await loadCurriculum('1');}
    if(name==='course'){showPage('course');$('course-heading').textContent=title;renderCourse(topics,1,false,()=>{},false);}
    if(name==='messages'){showPage('messages');await loadConversations();await openConversation(person);}
    if(name==='notifications'){showPage('notifications');$('notifications-list').querySelector('details').open=true;}
    if(name==='document-check'){showPage('document-check');await chooseDocument();$('document-groups').querySelector('[value=academic]').checked=true;renderDocumentResults([{id:'doaj',checked:3,sampled:3,matches:[{text:'Фрагмент проверенной учебной работы',sources:[{title:token,url:'https://example.invalid'}]}]}]);document.querySelector('.document-manual').open=true;}
    if(name==='settings'){showPage('settings');await loadAISettings();document.querySelector('#page-settings .key-guide').open=true;$('ai-saved-profiles').replaceChildren(new Option(title+' '+token,'1'));}
    if(['contacts','profile','schedule','grades','news','library','webinars','documents'].includes(name)){await showResource(name);}
    if(name==='assignment') reader('/mod/assign/view.php?id=9',[{token:'demo',upload:true,maxFiles:1,allowedExtensions:['.pdf'],uploadRules:'Работу оформить и прикрепить в формате PDF.',existingCount:0,buttons:['Сохранить ответ'],groups:[]}],[p('Прочитайте условие работы и приложите готовый файл.')]);
    if(name==='quiz') reader('/mod/quiz/attempt.php?attempt=42&cmid=8',[quiz]);
    if(name==='quiz-choice'){
      const radio={...quiz,groups:quiz.groups.map((g,i)=>({...g,widgets:[
        {kind:'radio',name:'q'+i,label:'Вариант с непрерывным идентификатором: '+token,caption:[],options:[],value:'1'},
        {kind:'radio',name:'q'+i,label:'Другой вариант ответа',caption:[],options:[],value:'2'}
      ]}))};reader('/mod/quiz/attempt.php?attempt=42&cmid=8',[radio]);await Promise.resolve();
      const label=document.querySelector('.quiz-work .activity-choice');label.append(element('small','quiz-ai-label','Подсказка ИИ'));
    }
    if(name==='history'){reader('/mod/quiz/view.php?id=8',[],[node('table',node('thead',node('tr',...['Попытка','Состояние','Баллы','Оценка','Просмотр'].map(t=>node('th',t)))),node('tbody',node('tr',...['1','Завершена','8','Отлично','Просмотр ответа'].map(t=>node('td',t)))))]);}
    if(name==='book'){reader('/mod/book/view.php?id=1',[],[p('Глава 1. Введение в дисциплину'),p(token)]);}
    if(name==='pdf'){reader('/mod/page/view.php?id=6',[],[p('Учебное пособие')]);const img='data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="600" height="780"><rect width="100%" height="100%" fill="white"/><text x="50" y="80" font-size="32">Учебные материалы</text></svg>');appendPdf($('reader-content'),{total:30,image:img},9,()=>{});}
    if(name==='key-modal'){showPage('settings');$('key-dialog').showModal();}
    if(name==='notice-modal') {showPage('curriculum');openStudentCardDialog({program:'demo',title:'Карточка студента',message:'Ознакомьтесь с информацией, затем выберите действие. '+token});}
    if(name==='update-modal'){showPage('settings');showUpdateDialog('Проверка обновлений. '+token,true);}
    if(name==='title-modal'){showPage('reader');requestAssignmentProfile({name:'Демо',group:'Группа',specialty:title});}
    return document.querySelector('.page:not(.hidden)').id;
  };
}
