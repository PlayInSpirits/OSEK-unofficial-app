const $ = (id) => document.getElementById(id);
const serverLoading = 'Загружаю информацию с сервера...';
let model = { courses: [], events: [], deadlines: [], notifications: [] };
let currentConversation = null;
let messagesLoaded = false;
let conversationListVersion = 0;
let activeResource = '';
let resourceVersion = 0;
let topicVersion = 0;
let readerVersion = 0;
let libraryPage = 0;
let libraryQuery = '';
const readerHistory = [];
const activityModules = new Set(['quiz', 'assign', 'assignauto', 'assignpractice']);
const isCourseActivity = item => activityModules.has(item.kind) || /^(?:практическ(?:ое занятие|ая работа|ое задание)|тест|(?:промежуточная |итоговая )?аттестация|(?:демонстрационный )?экзамен)(?:\s|:|$)/i.test(item.title);
let courseReference = null;
let referenceVersion = 0;
const imageObserver = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    const image = entry.target;
    imageObserver.unobserve(image);
    loadCourseImage(image);
  }
}, {rootMargin: '250px'});

const readerAssets = new Map();
let readerAssetBytes = 0;

function rememberReaderAsset(key, value, bytes) {
  if (readerAssets.has(key) || bytes > 16_000_000) return;
  while (readerAssetBytes + bytes > 16_000_000) {
    const oldest = readerAssets.keys().next().value;
    readerAssetBytes -= readerAssets.get(oldest).bytes;
    readerAssets.delete(oldest);
  }
  readerAssets.set(key, {value, bytes});
  readerAssetBytes += bytes;
}

async function savedPdfPage(url, index, book = false) {
  const key = `${book ? 'book' : 'pdf'}:${index}:${url}`;
  if (readerAssets.has(key)) return readerAssets.get(key).value;
  const account = accountVersion;
  const api = window.pywebview.api;
  const result = await (book ? api.lesson_pdf_page(url, index) : api.pdf_page(url, index));
  if (result.ok && account === accountVersion) rememberReaderAsset(key, result, result.data.image.length);
  return result;
}

function teacherPhoto(url, className = 'teacher-avatar') {
  const image = element('img', className);
  image.alt = '';
  image.dataset.sdoImage = url;
  imageObserver.observe(image);
  return image;
}
const sectionTitles = {
  documents: 'Документы и платежи',
  schedule: 'Учебный график',
  grades: 'Зачётная книжка',
  official: 'Официальные уведомления',
  webinars: 'Вебинары',
  library: 'Вебинары',
  news: 'Новости',
  profile: 'Профиль',
  contacts: 'Контакты колледжа',
  material: 'Учебный материал',
};
const programSections = new Set(['documents', 'schedule', 'grades', 'official']);
const materialLabels = {
  mvideo: 'Видео',
  nwresource: 'Материал',
  page: 'Страница',
  book: 'Книга',
  gbooks: 'Книга',
  quiz: 'Тест',
  assign: 'Задание',
  assignauto: 'Работа с загрузкой ответа',
  assignpractice: 'Практическое задание',
  forum: 'Форум',
};
let programRequest;
let accountVersion = 0;
let progressVersion = 0;
let planVersion = 0;
let notificationReads = Promise.resolve(), notificationWriteEpoch=0;
const pendingNotificationWrites=new Set();
let courseReturnPage = "courses";
const progressCache = new Map();
const dayCache = new Map();
let homeCacheOwner = '';
let cachedPrograms = [];
let cachedPanels = {};
let cachedProfile = null;
let nativeDrag = false;
let lastSound = 0;
function playInterfaceSound(name) {
  if (!$('notification-sounds').checked || (name === 'navigation' && performance.now() - lastSound < 150)) return;
  lastSound = performance.now();
  new Audio(`sounds/${name}.wav`).play().catch(() => {});
}
let cacheTimer, cacheWrites=Promise.resolve();
function flushHomeCache() {
  clearTimeout(cacheTimer);
  const owner=homeCacheOwner, account=accountVersion;
  if (!owner || !window.pywebview?.api?.save_home_cache) return cacheWrites;
  // Serialise saves across callbacks: a slow previous write must not overwrite the committed result.
  cacheWrites=cacheWrites.catch(()=>{}).then(()=>{
    if (owner!==homeCacheOwner || account!==accountVersion) return;
    return window.pywebview.api.save_home_cache(owner,{
      ...(overallProgramsConfirmed || cachedPrograms.length ? {programs:cachedPrograms} : {}),
      planPresentation:{schema:1,plans:[...planPresentation.values()]},
      ...(syncedTeachers.size || teachersSyncComplete ? {syncedTeachers:{schema:1,complete:teachersSyncComplete,items:[...syncedTeachers.values()]}} : {}),
      ...(overallSnapshot || overallPhase==='settled' ? {overallProgress:overallSnapshot} : {}),
      days:[...dayCache].slice(-28),panels:cachedPanels,profile:cachedProfile,dashboard:{courses:[],profile:model.profile},
    });
  }).catch(()=>{});
  return cacheWrites;
}
function scheduleHomeCache() {
  if(!homeCacheOwner) return;
  clearTimeout(cacheTimer); cacheTimer=setTimeout(flushHomeCache,250);
}
window.addEventListener('pagehide',flushHomeCache);
function closeCustomSelectMenus(except = null) {
  document.querySelectorAll('.custom-select-menu:not(.hidden)').forEach(menu => {
    if (except && menu === except) return;
    menu.classList.add('hidden');
    menu.classList.remove('open-up');
    menu.style.maxHeight = '';
    menu.previousElementSibling?.setAttribute('aria-expanded', 'false');
    menu.closest('.custom-select')?.classList.remove('is-open');
    menu.closest('.activity-select-field')?.classList.remove('is-open');
  });
}
document.addEventListener('click', event => {
  if (event.target.closest('.custom-select')) return;
  closeCustomSelectMenus();
});
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  const focusedMenu = document.activeElement?.closest?.('.custom-select-menu:not(.hidden)');
  const returnTrigger = focusedMenu?.previousElementSibling;
  closeCustomSelectMenus();
  if (returnTrigger?.focus) returnTrigger.focus();
});
// Prevent WebKitGTK / WebView2 from replacing the app with a dropped local file (PDF, image, HTML).
function blockFileNavigation(event) {
  const types = Array.from(event.dataTransfer?.types || []);
  if (!types.includes('Files') || event.defaultPrevented) return;
  event.preventDefault();
  if (event.type === 'dragover' && event.dataTransfer) event.dataTransfer.dropEffect = 'none';
}
window.addEventListener('dragover', blockFileNavigation);
window.addEventListener('drop', blockFileNavigation);

// Display-only snapshots are never inserted into these live permission/semester maps.
const homePlanCache = new Map(), planMeta = new Map(), planPresentation = new Map();
let cachedConversations = [];
const syncedTeachers = new Map();
let teachersSyncComplete = false;
// These tokens represent only the current screen's outstanding navigation, never an auth grant.
const studyNavigation = new Map(), studyWaiters = new Set();
// Catalog verification is shared by all three screens. Let independent reads and active coursework
// finish first; a progress sweep may obtain its own missing live plan, never wait on itself.
const standardReads=new Set();
function holdStandardRead() {
  const token=Symbol();standardReads.add(token);
  return ()=>{if(standardReads.delete(token)) notifyStudyLane();};
}
async function catalogSlot(account, progressDependency=false) {
  while(account===accountVersion && homeCacheOwner &&
        (backgroundPaused() || standardReads.size || (progressLoading && !progressDependency))) {
    await new Promise(resolve=>{const wake=()=>{studyWaiters.delete(wake);resolve();};studyWaiters.add(wake);});
  }
  return Boolean(account===accountVersion && homeCacheOwner);
}
let savedClickSequence=0;
const pendingSavedTargets=new Map();
let retryStudyTimer, progressPostponed=false, progressDeferrals=0, progressRateResumeAt=0;
function backgroundPaused() {
  return document.hidden || studyNavigation.size>0 || quizSession || parkedQuiz || submittingWork || activityRequests ||
    pausedDrafts.size>0 || activeReadings().some(activeReading);
}
function notifyStudyLane() {
  // Wake on real state changes. A parked assignment can stay open for hours without polling the native bridge.
  for (const wake of [...studyWaiters]) wake();
  if(pendingDayRefresh && !backgroundPaused()) queueMicrotask(refreshPendingDay);
  if (progressPostponed && !backgroundPaused() && homeCacheOwner && !$('page-home').classList.contains('hidden')) {
    progressPostponed=false;queueMicrotask(queueProgress);
  }
}
function holdStudyNavigation(page) {
  const token=Symbol(page); studyNavigation.set(page,token);
  return () => {
    if (studyNavigation.get(page)===token) {studyNavigation.delete(page);notifyStudyLane();}
  };
}
async function backgroundSlot(account, current=()=>true) {
  while (account===accountVersion && homeCacheOwner && current() && backgroundPaused()) {
    await new Promise(resolve=>{const wake=()=>{studyWaiters.delete(wake);resolve();};studyWaiters.add(wake);});
  }
  return Boolean(account===accountVersion && homeCacheOwner && current());
}
class DeferredStudyRead extends Error {}
// Only for idempotent, unrelated dashboard reads. Never wrap a form, upload or any mutating action.
async function idleDashboardRead(account, read, current=()=>true) {
  for (let delay=400; await backgroundSlot(account,current); delay=Math.min(5000, delay*2)) {
    if (account!==accountVersion || !current() || !homeCacheOwner) break;
    if (backgroundPaused()) continue;
    const result=await read();
    if (result?.deferred!==true) return result;
    await new Promise(r=>setTimeout(r,delay));
  }
  return null;
}
function retryLearningWhenIdle(account,delay=750) {
  if (account!==accountVersion || retryStudyTimer) return;
  // Browser and bridge state changes can arrive in either order; don't hot-loop native "deferred" responses.
  retryStudyTimer=setTimeout(async()=>{
    if (account!==accountVersion || !await backgroundSlot(account)) return;
    if (account!==accountVersion) return;
    retryStudyTimer=null;
    if (!overallProgramsConfirmed && await renderHomePrograms()===false) return;
    if (account!==accountVersion || backgroundPaused()) {retryLearningWhenIdle(account);return;}
    const page=document.querySelector('.page:not(.hidden)')?.id;
    if (page==='page-courses') refreshCourseCatalog();
    else if (page==='page-curriculum') loadCurriculum($('curriculum-program').value);
    else if (page==='page-home') queueProgress();
  },delay);
}
function resetStudyLane(){
  clearTimeout(retryStudyTimer);retryStudyTimer=null;progressPostponed=false;progressDeferrals=0;progressRateResumeAt=0;standardReads.clear();studyNavigation.clear();notifyStudyLane();
}
let programsUnavailable = false;
const sectionCache = new Map();
const pendingProgress = new Set();
let progressLoading = false, progressRun = 0;
let overallSnapshot = null, overallPhase = 'initial', overallProgramsConfirmed = false;
let dayVersion = 0;
let selectedDay = new Date();
let visibleMonth = new Date(selectedDay.getFullYear(), selectedDay.getMonth(), 1);
let selectedDayEvents = null;
const monthFormat = new Intl.DateTimeFormat('ru-RU', {month: 'long', year: 'numeric'});
const dayFormat = new Intl.DateTimeFormat('ru-RU', {dateStyle: 'full'});
const navGroups = [...document.querySelectorAll('.nav-group')];
const sectionNav = $('app-navigation');
const titleBar = sectionNav.closest('.app-header');
// Withdraw only information that no longer fits, in increasing order of cost.
// Desktop labels and their original grid remain intact whenever there is room.
const sectionButtons = [...sectionNav.children].map(node => node.matches('details') ? node.querySelector('summary') : node);
const labelPriority = [0, 2, 4, 1, 3];
let navDensity = -1;
function setNavDensity(level) {
  if (level === navDensity) return;
  navDensity = level;
  titleBar.toggleAttribute('data-short-account', level >= 1);
  titleBar.toggleAttribute('data-symbol-brand', level >= 2);
  labelPriority.forEach((index, priority) => sectionButtons[index].toggleAttribute('data-icon-only', level >= 3 + priority));
  titleBar.toggleAttribute('data-no-brand', level >= 8);
  titleBar.toggleAttribute('data-quiet-actions', level >= 9);
}
function syncNavRoutes() {
  const quiet = titleBar.hasAttribute('data-quiet-actions');
  for (const other of titleBar.querySelectorAll('.secondary-shortcut')) {
    const direct = titleBar.querySelector('.quick-icon[data-page="' + other.dataset.page + '"]');
    other.classList.toggle('active', quiet && direct.classList.contains('active'));
  }
  for (const node of titleBar.querySelectorAll('.nav, .nav-group > summary')) {
    const branch = node.tagName === 'SUMMARY';
    const current = branch ? Boolean(node.parentElement.querySelector('.nav.active')) : node.classList.contains('active');
    if (current && !(quiet && node.matches('.quick-icon'))) node.setAttribute('aria-current', branch ? 'location' : 'page');
    else node.removeAttribute('aria-current');
  }
}
// Tab should expose the whole target, not merely the sliver the browser
// considers "in view". Scroll the rail alone; never scroll the current page.
function revealSectionButton(button) {
  if (!titleBar.hasAttribute('data-scroll-rail') || !sectionButtons.includes(button)) return;
  const rail = sectionNav.getBoundingClientRect(), item = button.getBoundingClientRect();
  if (item.left < rail.left + 1) sectionNav.scrollLeft += item.left - rail.left - 1;
  else if (item.right > rail.right - 1) sectionNav.scrollLeft += item.right - rail.right + 1;
}
sectionNav.addEventListener('focusin', event => {
  revealSectionButton(event.target);
  requestAnimationFrame(() => { if (document.activeElement === event.target) revealSectionButton(event.target); });
});
function fitTitleBar() {
  if (!titleBar.offsetWidth) return;
  // Try the previous density first; resizing by a pixel normally tests only
  // one additional state. Measurements use the current names and font metrics.
  const railFits = () => sectionNav.scrollWidth <= sectionNav.clientWidth + 1;
  const previous = navDensity, focused = document.activeElement;
  let level = Math.max(0, navDensity);
  setNavDensity(level);
  if (!railFits()) {
    while (level < 9 && !railFits()) setNavDensity(++level);
  } else {
    while (level > 0) {
      setNavDensity(level - 1);
      if (!railFits()) { setNavDensity(level); break; }
      --level;
    }
  }
  titleBar.toggleAttribute('data-scroll-rail', !railFits());
  if (previous !== navDensity) {
    syncNavRoutes();
    if (focused && focused.matches('.quick-icon') && navDensity === 9) titleBar.querySelector('.account-menu > summary').focus();
    if (focused && focused.matches('.secondary-shortcut') && navDensity < 9) {
      closeNavigation(); titleBar.querySelector('.quick-icon[data-page="' + focused.dataset.page + '"]').focus();
    }
  }
  revealSectionButton(document.activeElement);
  for (const group of navGroups) if (group.open) fitNavigation(group);
}
const logAction = (kind, detail = '') => { const task = window.pywebview?.api?.log_event?.(kind, String(detail)); if (task?.catch) task.catch(() => {}); };

function animateIn(node) {
  if (!node || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  for (const animation of node.getAnimations()) {
    if (animation.id === 'osek-enter') animation.cancel();
  }
  node.animate([
    {opacity: 0, transform: 'translateY(7px)'},
    {opacity: 1, transform: 'translateY(0)'},
  ], {id: 'osek-enter', duration: 170, easing: 'ease-out'});
}

// Reveal the actual response, even when the heading appeared much earlier.
// No transforms on text, SVGs or photos. A newer response replaces the previous animation.
function revealContent(node, delay = 0) {
  if (!node.animate || node.closest('.hidden') || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  for (const animation of node.getAnimations()) {
    if (animation.id === 'osek-content') animation.cancel();
  }
  node.animate([{opacity: 0}, {opacity: 1}], {
    id: 'osek-content', duration: 310, delay, fill: 'backwards', easing: 'cubic-bezier(.22,.6,.35,1)'
  });
}

function renderNotificationCount() {
  const count = model.unread_notifications || 0;
  const badge = $('count-notifications');
  badge.textContent = count;
  badge.classList.toggle('hidden', !count);
  const bell = badge.closest('button');
  bell.setAttribute('aria-label', count ? `Уведомления СДО, непрочитанных: ${count}` : 'Уведомления СДО');
}

function markNotification(item) {
  if (!item.id || item.read || item.marking) return;
  const account = accountVersion;
  const token=Symbol();pendingNotificationWrites.add(token);++notificationWriteEpoch;
  item.marking = true;
  notificationReads = notificationReads.then(async () => {
    if (account !== accountVersion) return;
    try {
      const result = await window.pywebview.api.mark_notification_read(item.id);
      if (account !== accountVersion) return;
      if (!result.ok) throw Error(result.error);
      const current = model.notifications.find(notification => notification.id === item.id);
      if (result.data.unread !== null) model.unread_notifications = result.data.unread;
      else if (current && !current.read) model.unread_notifications = Math.max(0, (model.unread_notifications || 0) - 1);
      item.read = true;
      if (current) current.read = true;
      renderNotificationCount();
    } catch (error) {
      if (account === accountVersion) showMessage(error.message || 'Не удалось отметить уведомление прочитанным');
    } finally {
      item.marking = false;pendingNotificationWrites.delete(token);
    }
  });
}

function showMessage(text) {
  $('message').textContent = text;
  $('message').classList.toggle('hidden', !text);
}
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}
function empty(parent, text) { parent.replaceChildren(element('p', 'empty', text)); }

async function getPrograms() {
  const request = programRequest || (programRequest=window.pywebview.api.programs());
  const result = await request;
  if (result.deferred===true) {
    if (programRequest===request) programRequest=null;
    throw new DeferredStudyRead();
  }
  if (!result.ok) {
    if (programRequest===request) programRequest=null;
    throw Error(result.error);
  }
  if (!result.data.length) throw Error('В этой учётной записи нет доступных учебных программ');
  return result.data;
}

function paintPrograms(selector, programs) {
  const selected = selector.value;
  const unique = new Map(programs.map(program => [String(program.id), program]));
  selector.replaceChildren(...Array.from(unique, ([id, program]) => {
    const option = element('option', '', program.label || 'Программа ' + id);
    option.value = id;
    option.selected = program.active;
    return option;
  }));
  if (unique.has(selected)) selector.value = selected;
}

async function fillPrograms(selector) {
  if (selector.options.length) return;
  const version = accountVersion;
  const programs = await getPrograms();
  if (version !== accountVersion || selector.options.length) return;
  paintPrograms(selector, programs);
}

let quizSession = null;
let parkedQuiz = null;
let submittingWork = false;
let quickReturn = null;
// Unlike a read-only page, a detached assignment owns input controls and
// native attachment tokens. Keep the actual nodes; never copy private text
// or attachment paths to disk, and never reconstruct or submit answers.
const pausedDrafts = new Map();
function readerDraft() {
  const reading=readerHistory.at(-1);
  if (!reading) return false;
  return Boolean(reading.dirtyAnswer || $('reader-content').querySelector('textarea[aria-label="Вопрос преподавателю"]')?.value);
}
function parkDraft() {
  if (!readerDraft() || quizSession) return;
  const reading=readerHistory.at(-1);
  pausedDrafts.set(reading,readerSnapshot());
  updateQuizBanner();
}
function updateQuizBanner() {
  for (const [reading,snapshot] of pausedDrafts) {
    if (reading.dirtyAnswer || snapshot.body.some(node=>node.querySelector?.('textarea[aria-label="Вопрос преподавателю"]')?.value)) continue;
    pausedDrafts.delete(reading);
  }
  const back=$('return-to-quiz'), last=[...pausedDrafts.keys()].at(-1);
  back.classList.toggle('hidden', !parkedQuiz && !last);
  back.textContent = parkedQuiz ? 'Вернуться к тесту' : last?.section === 'teacher' ? 'Вернуться к сообщению' : 'Вернуться к заданию';
}

function readerSnapshot() {
  return {history: readerHistory.slice(), scroll: document.querySelector('main.content').scrollTop,
    title: $('reader-title').textContent, status: $('reader-status').textContent,
    reference: courseReference, body: [...$('reader-content').childNodes],
    quizDeadlineMs};
}

function parkQuiz() {
  parkedQuiz = readerSnapshot();
  quizSession = null;
  updateQuizBanner();
}

function restoreQuiz() {
  if (!parkedQuiz) return false;
  const state = parkedQuiz;
  parkedQuiz = null;
  quizSession = state.history.at(-1);
  paintReaderSnapshot(state);
  updateQuizBanner();
  return true;
}

function paintReaderSnapshot(state) {
  pausedDrafts.delete(state.history.at(-1));
  updateQuizBanner();
  readerHistory.splice(0, readerHistory.length, ...state.history);
  showPage('reader');
  $('reader-title').textContent = state.title;
  $('reader-status').textContent = state.status;
  syncQuizResultsNavigation(state.history.at(-1));
  $('reader-content').replaceChildren(...state.body);
  syncCourseReference(state.reference);
  if (state.quizDeadlineMs > Date.now()) {
    startQuizTimer(Math.ceil((state.quizDeadlineMs - Date.now()) / 1000));
  }
  mountQuizPanels();
  syncQuestionAIButtons();
  $('quiz-toolbox').querySelector('.study-ai-account select')?.dispatchEvent(new Event('refresh-ai-profiles'));
  document.querySelector('main.content').scrollTop = state.scroll;
}

$('return-to-quiz').addEventListener('click', () => {
  if (!submittingWork && !restoreQuiz() && pausedDrafts.size) paintReaderSnapshot([...pausedDrafts.values()].at(-1));
});

function showPage(page, program = '') {
  ++savedClickSequence;
  closeNavigation();
  if (page!=='course' && studyNavigation.delete('course')) ++topicVersion;
  if (page!=='reader') studyNavigation.delete('reader');
  if (page !== 'resources') ++resourceVersion;
  logAction('tab', page);
  if (homeCacheOwner && !$('page-' + page)?.matches('.page:not(.hidden)')) playInterfaceSound('navigation');
  if (!['resources', 'reader', 'course'].includes(page)) sessionStorage.setItem('osek-page', page);
  if (page !== 'reader') {
    closeCustomSelectMenus();
    if (quizSession) parkQuiz(); else parkDraft();
    clearQuizTimer();
    pendingQuizFocus = null;
    readerHistory.length = 0;
    ++readerVersion;
    $('reader-content').replaceChildren();
    syncCourseReference(null);
  }
  document.querySelectorAll('.page').forEach(node => node.classList.toggle('hidden', node.id !== 'page-' + page));
  document.querySelectorAll('.nav').forEach(node => node.classList.toggle('active', node.dataset.page === page || page === 'course' && node.dataset.page === 'courses'));
  syncNavRoutes();
  document.querySelector('main.content').scrollTop = 0;
  notifyStudyLane();
  queueUpdateSync();
  if (page === 'home') queueProgress();
  if (page === 'courses') refreshCourseCatalog();
  if (page === 'curriculum') loadCurriculum(program || $('nav-program').value);
  if (page === 'messages' && $('back-to-conversations').classList.contains('hidden')) {
    loadConversations().catch(()=>{});
    ensureTeachersSynced().catch(()=>{});
  }
  if (page === 'notifications') refreshNotificationPage().catch(()=>{});
  if (page === 'settings') loadAISettings().catch(() => { $('ai-settings-status').textContent = 'Не удалось прочитать настройки ИИ.'; });
}

function internalLink(title, action) {
  const link = element('a', 'internal-link', title);
  link.href = '#';
  link.addEventListener('click', event => {
    event.preventDefault();
    action();
  });
  return link;
}

async function loadCourseImage(image) {
  if (!image.isConnected) return;
  try {
    const url = image.dataset.sdoImage;
    const account = accountVersion;
    const decorative=!!image.closest('#home-plan,#curriculum-list,.account-menu');
    const result = decorative ? await idleDashboardRead(account,()=>window.pywebview.api.course_image(url,true),
      ()=>image.isConnected && !image.closest('.page.hidden')) : await window.pywebview.api.course_image(url);
    if (!result) {if (image.isConnected) imageObserver.observe(image); return;}
    if (!result.ok) throw Error(result.error);
    if (account !== accountVersion) return;
    if (url.includes('/mod_gbooks/pages/')) rememberReaderAsset(url, result.data, result.data.length);
    if (image.isConnected) {
      image.src = result.data;
      if (image.classList.contains('message-avatar-img')) image.closest('.message-avatar')?.classList.add('has-photo');
    }
  } catch (error) {
    if (!image.isConnected) return;
    if (image.classList.contains('message-avatar-img')) { image.remove(); return; }
    image.replaceWith(element('p', 'muted', error.message || 'Не удалось открыть изображение.'));
  }
}

function renderSourceNode(value, follow = openMaterial) {
  if (typeof value === 'string') return document.createTextNode(value);
  const node = element(value.tag);
  for (const [key, data] of Object.entries(value.attrs)) {
    if (key === 'href') continue;
    if (key === 'src' && value.tag === 'img' && new URL(data).pathname.startsWith('/pluginfile.php/')) {
      const cached = readerAssets.get(data);
      if (cached) node.src = cached.value;
      else {
        node.dataset.sdoImage = data;
        imageObserver.observe(node);
      }
      continue;
    }
    node.setAttribute(key, data);
  }
  if (value.tag === 'img') node.loading = 'lazy';
  if (value.tag === 'audio' || value.tag === 'video') {
    node.controls = true;
    node.preload = 'none';
  }
  if (value.tag === 'a' && value.attrs.href) {
    node.href = '#';
    node.addEventListener('click', event => {
      event.preventDefault();
      follow(value.attrs.href, node.textContent.trim());
    });
  }
  node.append(...value.children.map(child => renderSourceNode(child, follow)));
  return value.tag === 'video' ? renderLectureVideo(node) : node;
}

function renderLectureVideo(video) {
  const box = element('div', 'lecture-video');
  const status = element('p', 'muted', 'Видео готовится к воспроизведению.');
  status.setAttribute('role', 'status');
  const expand = element('button', 'ghost', 'На весь экран');
  expand.type = 'button';
  const dialog = element('dialog', 'lecture-fullscreen');
  const close = element('button', 'ghost', 'Выйти из полноэкранного режима');
  close.type = 'button';
  close.onclick = () => dialog.close();
  dialog.addEventListener('close', () => box.prepend(video));
  dialog.append(close);
  expand.onclick = async () => {
    try {
      if (video.requestFullscreen) {
        await video.requestFullscreen();
        return;
      }
    } catch { /* The embedded player may not expose native fullscreen. */ }
    dialog.prepend(video);
    dialog.showModal();
  };
  video.addEventListener('loadstart', () => { status.textContent = 'Загружаю видеолекцию…'; });
  video.addEventListener('loadedmetadata', () => { status.textContent = ''; });
  video.addEventListener('error', () => { status.textContent = 'Видео недоступно во встроенном плеере.'; });
  video.querySelectorAll('source').forEach(source => source.addEventListener('error', () => {
    if (!video.duration) status.textContent = 'Видео недоступно во встроенном плеере.';
  }));
  box.append(video, expand, status, dialog);
  return box;
}

async function showResource(section, title = '', url = '', program = '') {
  const version = ++resourceVersion;
  const switching = !$('page-resources').classList.contains('hidden') && activeResource !== section;
  activeResource = section;
  showPage('resources');
  logAction('tab', section);
  document.querySelectorAll('[data-section]').forEach(button => {
    button.classList.toggle('active', button.dataset.section === section || section === 'webinars' && button.dataset.section === 'library');
  });
  syncNavRoutes();
  const content = $('resource-content');
  $('resource-title').textContent = title || sectionTitles[section];
  let painted = false;
  if (switching) revealContent($('resource-title'));
  const paint = data => {
    content.replaceChildren();
    if (data.title && !title) $('resource-title').textContent = data.title;
    if (section === 'profile') renderProfile(data);
    else if (section === 'webinars') renderWebinars(data);
    else if (section === 'library') renderLibrary(data);
    else appendBlocks(content, data.blocks);
    if (!painted) revealContent(content);
    painted = true;
  };
  if (section === 'contacts') {
    $('resource-program-label').classList.add('hidden');
    $('resource-status').textContent = '';
    content.replaceChildren();
    renderCollegeContacts();
    revealContent(content);
    return;
  }
  let cached;
  $('resource-status').textContent = serverLoading;
  const needsProgram = programSections.has(section);
  const selector = $('resource-program');
  $('resource-program-label').classList.toggle('hidden', !needsProgram);
  const unlock=holdStandardRead();
  try {
    if (needsProgram && !selector.options.length) {
      content.replaceChildren();
      await fillPrograms(selector);
      if (version !== resourceVersion) return;
    }
    if (needsProgram && program) selector.value = program;
    const key = section !== 'material' ? JSON.stringify([section, needsProgram ? selector.value : '', url,
      section === 'library' ? [libraryPage, libraryQuery] : null]) : null;
    cached = section === 'profile' ? cachedProfile : key && sectionCache.get(key);
    if (cached) {
      paint(cached);
      $('resource-status').textContent = section === 'profile' ? '' : 'Обновляю данные…';
    } else {
      content.replaceChildren();
    }
    const api = window.pywebview.api;
    const result = section === 'library'
      ? await api.recordings(libraryPage, libraryQuery)
      : await api.student_section(section, needsProgram ? selector.value : '', url, true);
    if (version !== resourceVersion) return;
    if (!result.ok) throw Error(result.error);
    $('resource-status').textContent = '';
    if (section === 'profile') rememberProfile(result.data);
    if (key) {
      sectionCache.set(key, result.data);
      if (sectionCache.size > 24) sectionCache.delete(sectionCache.keys().next().value);
    }
    if (!cached || JSON.stringify(cached) !== JSON.stringify(result.data)) paint(result.data);
  } catch (error) {
    if (version === resourceVersion) $('resource-status').textContent =
      cached ? (section === 'profile' ? '' : 'Не удалось обновить. Показаны последние загруженные данные.') : error.message;
  } finally {unlock();}
}

function appendBlocks(target, blocks, follow = openMaterial) {
  for (const block of blocks) {
    const panel = element('article', 'panel resource-block');
    if (block.tag === 'img') panel.classList.add('reader-book-page');
    panel.append(renderSourceNode(block, follow));
    for (const table of panel.querySelectorAll('table')) {
      const row = [...table.rows].find(r => r.cells.length >= 2 &&
        [...r.cells].slice(1).some(c => /^баллы$/i.test(c.textContent.trim())));
      if (!row) continue;
      table.classList.add('grading-table');
      if (/^баллы$/i.test(row.cells[row.cells.length - 1].textContent.trim())) table.classList.add('score-last');
      for (const cell of row.cells) {
        const label = cell.textContent.trim();
        if (/^дисциплина$/i.test(label)) cell.classList.add('grading-discipline');
        if (/^баллы$/i.test(label)) cell.classList.add('grading-score');
      }
    }
    target.append(panel);
  }
}

function materialSection(url) {
  const address = new URL(url);
  if (address.pathname === '/calendar/view.php' && address.searchParams.get('view') === 'day') return 'calendar_day';
  if (address.hostname === 'sdo.vgaps.ru' && address.pathname === '/library.php') return 'recording';
  return address.pathname.toLowerCase().endsWith('.pdf') || address.pathname === '/report/studybook/getpdf.php'
    || (address.pathname === '/mod/gbooks/view.php' && address.searchParams.has('pdf')) ? 'pdf' : 'material';
}

function openMaterial(url, title, reference = null) {
  openReader(materialSection(url), title, url, '', reference);
}

function syncCourseReference(reference) {
  if (courseReference === reference) {
    if (reference) renderReferenceTopics();
    return;
  }
  ++referenceVersion;
  courseReference = reference;
  $('reader-layout').classList.toggle('reader-split', Boolean(reference));
  const panel = $('course-reference');
  panel.classList.toggle('hidden', !reference);
  if (reference) {
    $('course-reference-name').textContent = reference.course.title;
    renderReferenceTopics();
  } else {
    $('course-reference-content').replaceChildren();
  }
}

const pendingReferenceSections = new Set();

function syncReferenceSection(section) {
  const pending = pendingReferenceSections.has(section.dataset.summarySection);
  section.querySelectorAll('button').forEach(button => { button.disabled = pending || button.dataset.summaryReady === 'true'; });
  section.setAttribute('aria-busy', String(pending));
}

function renderReferenceTopics() {
  if (!courseReference) return;
  ++referenceVersion;
  $('course-reference-back').classList.add('hidden');
  const content = $('course-reference-content');
  content.replaceChildren();
  let section = element('div', 'reference-section');
  let topics = [];
  // Capture the owner; a cached result can arrive after the next section has been built.
  function finishSection(section, topics) {
    if (!section.firstChild) return;
    const reader = readerHistory.at(-1);
    const testOpen = reader && new URL(reader.originalUrl || reader.url).pathname.startsWith('/mod/quiz/');
    if (topics.length && testOpen) {
      const actions = element('div', 'reference-module-actions');
      section.querySelector('.reference-topic').before(actions);
      const sectionKey = JSON.stringify(topics.map(topic => topic.url));
      section.dataset.summarySection = sectionKey;
      const markReady = ready => {
        if (!ready) return;
        button.dataset.summaryReady = 'true';
        button.textContent = 'Выжимка раздела сохранена';
        syncReferenceSection(section);
      };
      const button = addStudyButton(actions, 'Создать выжимку раздела', async updateStatus => {
        if (pendingReferenceSections.size) return {ok: false, error: 'Другой раздел уже обрабатывается.'};
        pendingReferenceSections.add(sectionKey);
        syncReferenceSection(actions.parentElement);
        try {
          return await generateSectionSummaries(topics, updateStatus);
        } finally {
          pendingReferenceSections.delete(sectionKey);
          content.querySelectorAll('[data-summary-section]').forEach(syncReferenceSection);
        }
      }, markReady);
      const account = accountVersion;
      window.pywebview.api.study_pdf_topics(topics, 'cached').then(result => {
        if (account === accountVersion && section.isConnected && result.ok) {
          markReady(result.data.filter(item => item.markdown).length === topics.length);
        }
      }).catch(() => {});
      syncReferenceSection(section);
    }
    content.append(section);
  }
  for (const item of courseReference.topics) {
    if (item.kind === 'раздел') {
      finishSection(section, topics);
      section = element('div', 'reference-section');
      section.append(element('h3', 'topic-section-title', item.title));
      topics = [];
      continue;
    }
    if (!item.url || !/^тема\s+\d/i.test(item.title)) continue;
    const link = element('button', 'internal-link reference-topic-link', item.title);
    link.type = 'button';
    link.onclick = () => openReferenceMaterial(item.url, item.title);
    const row = element('div', 'reference-topic');
    row.append(link);
    if (!topics.some(topic => topic.url === item.url)) {
      topics.push({url: item.url, title: item.title, pdfs: []});
    }
    section.append(row);
  }
  finishSection(section, topics);
  if (!content.firstChild) empty(content, 'СДО не вернула материалы этого предмета.');
  $('course-reference').scrollTop = 0;
}

function referencePdfLinks(blocks) {
  const links = new Set();
  function visit(node) {
    if (!node || typeof node !== 'object') return;
    const href = node.tag === 'a' && node.attrs?.href;
    if (href && materialSection(href) === 'pdf') links.add(href);
    (node.children || []).forEach(visit);
  }
  blocks.forEach(visit);
  return [...links];
}

async function generateSectionSummaries(topics, updateStatus) {
  const api = window.pywebview.api;
  updateStatus('Проверяю материалы раздела…');
  const cached = await api.study_pdf_topics(topics, 'cached');
  if (!cached.ok) return cached;
  const saved = new Set(cached.data.filter(item => item.markdown).map(item => item.index));
  if (saved.size < topics.length) await requireGeminiKey(updateStatus);
  const missing = [];
  let lookupError = '';
  for (const [index, topic] of topics.entries()) {
    if (saved.has(index)) continue;
    try {
      const resolved = await resolveTopicMaterials(topic);
      if (resolved.pdfs.length || resolved.text) missing.push(resolved);
    } catch (error) {
      lookupError ||= error.message;
    }
  }
  if (!missing.length && !saved.size) {
    playInterfaceSound('error');
    return {ok: false, error: lookupError || 'В разделе нет доступного текста или PDF.'};
  }
  let generated = {ok: true, data: []};
  if (missing.length) {
    generated = await withElapsedTime(updateStatus, 'Gemini готовит конспект',
      () => api.study_pdf_topics(missing, 'generate'));
  }
  if (!generated.ok) { playInterfaceSound('error'); return generated; }
  if (generated.data.some(item => item.markdown)) playInterfaceSound('ready');
  const count = saved.size + generated.data.filter(item => item.markdown).length;
  if (!count) playInterfaceSound('error');
  const warning = [lookupError, ...generated.data.map(item => item.warning)].filter(Boolean).join(' ');
  const notice = [`PDF-конспекты доступны: ${count} из ${topics.length}.`, warning].filter(Boolean).join(' ');
  return {ok: count > 0, data: count === topics.length, error: warning || 'Gemini не смог прочитать материалы.', notice};
}

async function resolveTopicMaterials(topic) {
  if (topic.pdfs.length) return topic;
  if (materialSection(topic.url) === 'pdf') return {...topic, pdfs: [topic.url]};
  const result = await window.pywebview.api.student_section('material', '', topic.url);
  if (!result.ok) throw Error(result.error);
  const blocks = result.data.blocks || [];
  const pdfs = result.data.localLessonPdf || hasBookPages(blocks)
    ? [result.data.localLessonPdf || topic.url] : referencePdfLinks(blocks);
  if (pdfs.length) return {...topic, pdfs};
  if (result.data.forms?.length) throw Error('Для конспекта нужен учебный материал без формы ответа.');
  function plain(node) {
    if (typeof node === 'string') return node;
    if (!node || ['audio', 'video', 'img', 'source'].includes(node.tag)) return '';
    const body = (node.children || []).map(plain).join('');
    if (['th', 'td'].includes(node.tag)) return body + '\t';
    return ['br','div','p','li','section','tr','h1','h2','h3','h4','h5','h6'].includes(node.tag) ? body + '\n' : body;
  }
  const text = blocks.map(plain).join('\n').replace(/\n{3,}/g, '\n\n').trim();
  return {...topic, pdfs, text};
}

function mountTopicSummary(content, topic) {
  const api = window.pywebview.api;
  const actions = element('div', 'pdf-toolbar');
  const save = element('button', 'ghost', 'Скачать PDF');
  save.type = 'button';
  actions.append(save);
  const status = element('p', 'muted study-ai-status');
  status.setAttribute('role', 'status');
  const preview = element('div', 'study-summary');
  content.append(actions, status, preview);
  content.append(internalLink('Открыть материал колледжа', () => openReferenceMaterial(topic.url, topic.title)));
  streamReferencePdf(preview, index => api.study_summary_page(topic.title, topic.url, index),
    error => { status.textContent = error; });
  save.onclick = async () => {
    const done = holdUpdate();
    try {
      const result = await api.save_study_summary_pdf(topic.title, topic.url);
      if (!result.ok) status.textContent = result.error;
      else if (result.saved) status.textContent = 'PDF-конспект сохранён.';
    } finally {done();}
  };
}

function streamReferencePdf(target, fetchPage, showError, root = $('course-reference')) {
  const sentinel = element('div', 'summary-page-sentinel muted', serverLoading);
  sentinel.setAttribute('role', 'status');
  target.replaceChildren(sentinel);
  let index = 0;
  let loading = false;
  const observer = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) loadPage();
  }, {root, rootMargin: '0px 0px 300px'});
  async function loadPage() {
    if (loading) return;
    observer.unobserve(sentinel);
    if (!sentinel.isConnected) return;
    loading = true;
    sentinel.textContent = index === 0 ? serverLoading : 'Загружаю следующую страницу…';
    try {
      const result = await fetchPage(index);
      if (!sentinel.isConnected) return;
      if (!result.ok) throw Error(result.error);
      const page = element('img', 'pdf-page');
      page.alt = `Страница ${index + 1}`;
      page.src = result.data.image;
      await page.decode();
      if (!sentinel.isConnected) return;
      sentinel.before(page);
      index += 1;
      if (index < result.data.total) {
        sentinel.textContent = '';
        observer.observe(sentinel);
      }
      else sentinel.remove();
    } catch (error) {
      if (!sentinel.isConnected) return;
      showError(error.message, index);
      sentinel.remove();
    } finally {
      loading = false;
    }
  }
  loadPage();
}

function hasBookPages(blocks) {
  return blocks.some(node => node && typeof node === 'object' &&
    (node.tag === 'img' && node.attrs?.src?.includes('/mod_gbooks/pages/') || hasBookPages(node.children || [])));
}

function withoutReferencePdfLinks(blocks, links) {
  return blocks.flatMap(node => {
    if (!node || typeof node !== 'object') return [node];
    if (node.tag === 'a' && links.has(node.attrs?.href)) return [];
    if (!node.children?.length) return [node];
    const children = withoutReferencePdfLinks(node.children, links);
    return children.some(child => typeof child !== 'string' || child.trim())
      ? [{...node, children}] : [];
  });
}

async function openReferenceMaterial(url, title) {
  if (!courseReference || submittingWork) return;
  const version = ++referenceVersion;
  const content = $('course-reference-content');
  $('course-reference-back').classList.remove('hidden');
  empty(content, serverLoading);
  try {
    const section = materialSection(url);
    if ([...activityModules, 'forum', 'askquest'].includes(new URL(url).pathname.split('/')[2]) || !['material', 'pdf'].includes(section)) {
      throw Error('Откройте учебный материал этого предмета из списка тем.');
    }
    const api = window.pywebview.api;
    const result = section === 'pdf' ? {ok: true, data: {}} : await api.student_section('material', '', url,true,activeReadings().some(activeReading));
    if (version !== referenceVersion) return;
    if (!result.ok) throw Error(result.error);
    content.replaceChildren(element('h3', '', result.data.title || title || 'Учебный материал'));
    const blocks = result.data.blocks || [];
    const pdfLinks = section === 'pdf' ? [url] : referencePdfLinks(blocks);
    const topic = {url, title: result.data.title || title || 'Учебный материал', pdfs: []};
    const reading = readerHistory.at(-1);
    if (reading && new URL(reading.originalUrl || reading.url).pathname.startsWith('/mod/quiz/')) {
      const openSummary = element('button', 'ghost study-ai-button', 'Открыть выжимку материала колледжа');
      openSummary.type = 'button';
      openSummary.disabled = true;
      content.append(openSummary);
      api.study_pdf_topics([topic], 'cached').then(cached => {
        if (version !== referenceVersion || !cached.ok || !cached.data[0]?.markdown) return;
        openSummary.disabled = false;
        openSummary.onclick = () => {
          ++referenceVersion;
          content.replaceChildren(element('h3', '', topic.title));
          mountTopicSummary(content, topic);
          $('course-reference').scrollTop = 0;
        };
      }).catch(() => {});
    }
    const material = withoutReferencePdfLinks(blocks, new Set(pdfLinks));
    const book = hasBookPages(blocks);
    const lessonUrl = result.data.localLessonPdf || (book || (
      section === 'material' && !material.length && pdfLinks.length === 1
    ) ? url : '');
    const inline = lessonUrl ? [lessonUrl]
      : material.length ? blocks.map(block => block.embeddedPdf).filter(Boolean) : pdfLinks;
    if (!book) appendBlocks(content, withoutReferencePdfLinks(blocks, new Set(inline)), openReferenceMaterial);
    if (inline.length) {
      for (const pdfUrl of new Set(inline)) {
        const preview = element('div', 'study-summary');
        const status = element('p', 'muted study-ai-status');
        content.append(status, preview);
        streamReferencePdf(preview, index => savedPdfPage(pdfUrl, index, Boolean(lessonUrl)), (error, index) => {
          if (book && index === 0) {
            preview.remove();
            status.textContent = 'PDF недоступен. Загружаю страницы книги…';
            appendBlocks(content, material, openReferenceMaterial);
            content.querySelector('.reader-book-page img')?.addEventListener('load', () => { status.textContent = ''; }, {once: true});
          } else {
            status.textContent = error;
          }
        });
      }
    } else if (!material.length) {
      content.append(element('p', 'muted', 'СДО не вернула содержимое темы.'));
    }
    $('course-reference').scrollTop = 0;
  } catch (error) {
    if (version === referenceVersion) empty(content, error.message);
  }
}

$('course-reference-back').addEventListener('click', renderReferenceTopics);

function openReader(section, title, url, avatar = '', reference = null, verifiedReader=null) {
  if (parkedQuiz && section === 'material') {
    const parkedJob = workAddress(parkedQuiz.reading.section, parkedQuiz.reading.title, parkedQuiz.reading.originalUrl || parkedQuiz.reading.url);
    const nextJob = workAddress(section, title, url);
    if (parkedJob?.quiz && nextJob?.quiz && sameActivity(parkedJob, nextJob)) { restoreQuiz(); return; }
  }
  if (submittingWork) return;
  const stored=[...pausedDrafts].find(([reading])=>reading.section===section && [reading.url,reading.originalUrl].includes(url));
  if (stored) {parkDraft(); paintReaderSnapshot(stored[1]);return;}
  const job = workAddress(section,title,url);
  if (job && (updateRequired() || updateInstalling) &&
      !activeReadings().some(item => activeReading(item) && sameActivity(item,job))) {
    forbidNewWork(); return;
  }
  if (quizSession && readerHistory.at(-1) === quizSession) {
    let targetPath = '', targetAttempt = '', currentAttempt = '';
    try {
      const targetUrl = new URL(url);
      targetPath = section === 'material' ? targetUrl.pathname : '';
      targetAttempt = targetUrl.searchParams.get('attempt') || '';
      currentAttempt = new URL(quizSession.url).searchParams.get('attempt') || '';
    } catch {}
    if (['/mod/quiz/summary.php', '/mod/quiz/attempt.php'].includes(targetPath) &&
        currentAttempt && targetAttempt === currentAttempt) {
      quizSession.url = url;
      renderReader(verifiedReader);
      return;
    }
    if (targetPath !== '/mod/quiz/summary.php') { parkQuiz(); readerHistory.length = 0; }
  }
  startReaderEntry(section,title,url,avatar,reference);
  renderReader(verifiedReader);
}

function startReaderEntry(section,title,url,avatar,reference) {
  const current = document.querySelector('.page:not(.hidden)');
  const previous = readerHistory.at(-1);
  parkDraft();
  if (previous) previous.scroll = document.querySelector('main.content').scrollTop;
  const reading={
    section, title, url, originalUrl: url, avatar, reference: reference || previous?.reference || null,
    returnPage: current.id.slice(5),
    returnScroll: document.querySelector('main.content').scrollTop,
    scroll: 0, pdfIndex: 0,
  };
  readerHistory.push(reading);return reading;
}

function showReaderShell(reading) {
  showPage('reader');
  syncCourseReference(reading.reference);
  syncQuizResultsNavigation(null);
  const content = $('reader-content');
  content.replaceChildren();
  mountQuizPanels();
  $('reader-title').textContent = reading.title;
  $('reader-status').textContent = serverLoading;
  return content;
}

async function renderReader(verifiedReader=null) {
  const reading = readerHistory.at(-1);
  const version = ++readerVersion, release=holdStudyNavigation('reader'), account=accountVersion;
  const content=showReaderShell(reading);
  try {
    const api = window.pywebview.api;
    const result = verifiedReader && reading.section==='teacher' ? {ok:true,data:verifiedReader} : reading.section === 'pdf'
      ? await savedPdfPage(reading.url, reading.pdfIndex)
      : await api.student_section(reading.section, '', reading.url, ['material','teacher'].includes(reading.section),
          Boolean(workAddress(reading.section,reading.title,reading.url)));
    if (version !== readerVersion || account!==accountVersion) return;
    if (!result.ok) throw Error(result.error);
    if (reading.section === 'pdf') renderPdf(result.data, reading);
    else paintReader(result.data, reading);
    if (!reading.scroll && !content.querySelector('.activity-question')) revealContent(content);
    if (reading.section === 'pdf') $('reader-status').textContent = '';
    document.querySelector('main.content').scrollTop = reading.scroll;
  } catch (error) {
    if (version === readerVersion && account===accountVersion) $('reader-status').textContent = error.message;
  } finally {release();}
}

function decorateLiteratureList(content, title) {
  if (!/список\s+литературы|литература/i.test(title || '')) return;
  const blocks = [...content.querySelectorAll(':scope > .resource-block')];
  if (blocks.length !== 1) return;
  const panel = blocks[0];
  const paragraphs = [...panel.querySelectorAll('p')].filter(p => p.textContent.trim());
  const numbered = [];
  let updatedText = '';
  for (const p of paragraphs) {
    const text = p.textContent.replace(/\s+/g, ' ').trim();
    if (/^последнее\s+изменение\s*:/i.test(text)) {
      updatedText = text;
      continue;
    }
    const match = text.match(/^(\d+)\.\s+(.+)$/);
    if (!match) return;
    numbered.push({num: match[1], p});
  }
  if (!numbered.length) return;
  const list = element('div', 'literature-list');
  for (const {num, p} of numbered) {
    const card = element('article', 'panel literature-card');
    const badge = element('span', 'literature-num', num);
    const body = element('div', 'literature-body');
    const links = [...p.querySelectorAll('a')];
    const clone = p.cloneNode(true);
    clone.querySelectorAll('a').forEach(a => a.remove());
    let desc = clone.textContent.replace(/\s+/g, ' ').trim().replace(/^\d+\.\s+/, '');
    desc = desc.replace(/\s*[—–-]\s*URL\s*:\s*/gi, ' ').replace(/\s{2,}/g, ' ').trim();
    body.append(element('p', 'literature-text', desc));
    if (links.length) {
      const actions = element('div', 'literature-actions');
      for (const link of links) {
        const hrefText = link.textContent.trim();
        let label = 'Открыть источник ↗';
        if (/lanbook\.com/i.test(hrefText)) label = 'Открыть в ЭБС Лань ↗';
        else if (/urait\.ru/i.test(hrefText)) label = 'Открыть в Юрайт ↗';
        else if (/znanium/i.test(hrefText)) label = 'Открыть в Znanium ↗';
        else if (/iprbookshop|iprsmart/i.test(hrefText)) label = 'Открыть в IPR SMART ↗';
        link.className = 'ghost literature-link';
        link.textContent = label;
        actions.append(link);
      }
      body.append(actions);
    }
    card.append(badge, body);
    list.append(card);
  }
  panel.replaceWith(list);
  if (updatedText) list.after(element('p', 'muted literature-updated', updatedText));
}

function paintReader(data, reading) {
  const content = $('reader-content');
  content.replaceChildren();
  $('reader-status').textContent = data.notice || '';
  if (data.title) $('reader-title').textContent = data.title;
  if (data.url) reading.url = data.url;
  reading.quizReviewUrl = data.quizReviewUrl;
  if (data.course?.url) reading.course = data.course;
  if (data.assignmentInstructions) reading.assignmentInstructions = data.assignmentInstructions;
  if (!reading.assignmentInstructions && data.forms?.some(form => form.upload)) {
    const current = new URL(reading.url);
    const previous = readerHistory.slice(0, -1).reverse().find(item => {
      if (!item.assignmentInstructions) return false;
      const address = new URL(item.url);
      return current.searchParams.has('id') && current.origin === address.origin && current.pathname === address.pathname &&
        current.searchParams.get('id') === address.searchParams.get('id');
    });
    if (previous) reading.assignmentInstructions = previous.assignmentInstructions;
  }
  if (!reading.reference && reading.course?.url && data.forms?.some(form => form.upload) && !reading._loadingRef && window.pywebview?.api?.topics) {
    reading._loadingRef = true;
    const refAccount = accountVersion;
    window.pywebview.api.topics(reading.course.url).then(result => {
      if (refAccount !== accountVersion || readerHistory.at(-1) !== reading || !result?.ok || !result.data?.items) return;
      const topics = result.data.items.map(item => ({...item, description: materialLabels[item.kind] || ''}));
      reading.reference = {course: reading.course, topics};
      syncCourseReference(reading.reference);
      reading._refreshDraftControls?.();
    }).catch(() => {}).finally(() => { reading._loadingRef = false; });
  }
  syncQuizResultsNavigation(reading);
  const path = reading.section === 'material' ? new URL(reading.url).pathname : '';
  if (data.attemptCompleted) {reading.dirtyAnswer=false; reading.attemptFinished=true;}
  if (data.attemptCompleted && quizSession === reading) { quizSession = null; clearQuizTimer(); }
  else if (['/mod/quiz/attempt.php', '/mod/quiz/summary.php'].includes(path)) quizSession = reading;
  else if (quizSession === reading || path === '/mod/quiz/review.php') { quizSession = null; clearQuizTimer(); }
  if (['/mod/quiz/attempt.php', '/mod/quiz/summary.php'].includes(path) && Number.isInteger(data.quizTimeLeft) && data.quizTimeLeft > 0) {
    startQuizTimer(data.quizTimeLeft);
  } else if (!['/mod/quiz/attempt.php', '/mod/quiz/summary.php'].includes(path) || !data.quizTimeLeft) {
    clearQuizTimer();
  }
  if (data.contact) {
    renderTeacher(data.contact, content, reading.avatar);
  } else if (data.events) {
    const list = element('div', 'panel list');
    renderItems(list, data.events, 'event');
    content.append(list);
  } else {
    if (data.quizRetry && data.blocks.length) {
      const rules = element('section', 'panel resource-block quiz-start-rules');
      for (const block of data.blocks) rules.append(renderSourceNode(block));
      content.append(rules);
    } else {
      const inline = new Set(data.blocks.map(block => block.embeddedPdf).filter(Boolean));
      const pdfs = !data.forms?.length && path.startsWith('/mod/') &&
        !activityModules.has(path.split('/')[2]) ? referencePdfLinks(data.blocks) : [];
      const withoutPdf = pdfs.length ? withoutReferencePdfLinks(data.blocks, new Set(pdfs)) : data.blocks;
      const preferBookPdf = hasBookPages(data.blocks);
      const lessonUrl = data.localLessonPdf || (preferBookPdf || (
        !withoutPdf.length && pdfs.length === 1
      ) ? reading.originalUrl || reading.url : '');
      if (lessonUrl) {
        inline.clear();
        inline.add(lessonUrl);
      }
      else if (!withoutPdf.length) pdfs.forEach(url => inline.add(url));
      if (!lessonUrl) appendBlocks(content, inline.size ? withoutReferencePdfLinks(data.blocks, inline) : data.blocks);
      if (!lessonUrl && !inline.size && !data.forms?.length) decorateLiteratureList(content, data.title || reading.title);
      for (const url of inline) {
        const preview = element('div', 'study-summary');
        content.append(preview);
        streamReferencePdf(preview, index => savedPdfPage(url, index, Boolean(lessonUrl)), (error, index) => {
          if (!content.contains(preview)) return;
          if (preferBookPdf && index === 0) {
            preview.remove();
            appendBlocks(content, withoutPdf);
            $('reader-status').textContent = 'PDF недоступен. Загружаю страницы книги…';
            content.querySelector('.reader-book-page img')?.addEventListener('load', () => { $('reader-status').textContent = ''; }, {once: true});
          } else {
            $('reader-status').textContent = error;
          }
        }, document.querySelector('main.content'));
      }
    }
    if (['/mod/quiz/view.php', '/mod/quiz/review.php', '/mod/quiz/summary.php'].includes(path)) {
      decorateQuizResults(content);
      colorQuizGrades(content, reading.url);
    }
    if (typeof data.subscription === 'boolean') {
      const panel = element('div', 'panel resource-block');
      const button = element('button', 'primary', data.subscription ? 'Отписаться' : 'Подписаться');
      const status = element('p', 'muted');
      status.setAttribute('role', 'status');
      let subscribed = data.subscription;
      button.addEventListener('click', async () => {
        button.disabled = true;
        try {
          const result = await window.pywebview.api.set_meeting_subscription(reading.url, !subscribed);
          if (!result.ok) throw Error(result.error);
          subscribed = result.data.subscribed;
          button.textContent = subscribed ? 'Отписаться' : 'Подписаться';
          status.textContent = subscribed ? 'Подписка подтверждена СДО.' : 'Подписка отменена.';
        } catch (error) {
          status.textContent = error.message;
        } finally {
          button.disabled = false;
        }
      });
      panel.append(button, status);
      content.append(panel);
    }
    for (const form of data.forms || []) {
      const retry = data.quizRetry && form.buttons.length === 1 && /пройти|повтор|новая попытка/i.test(form.buttons[0]);
      content.append(renderActivityForm(retry ? {...form, buttons: ['Пройти тест заново']} : form, reading));
    }
    if (!content.hasChildNodes()) empty(content, 'СДО не вернула подробности.');
  }
  mountQuizPanels();
  if (quizDeadlineMs > 0 && (path === '/mod/quiz/summary.php' || !content.querySelector('.quiz-work'))) {
    content.prepend(createQuizTimerBadge());
  }
}

function syncQuizResultsNavigation(reading) {
  const exitBtn = $('reader-exit-attempt');
  if (exitBtn) {
    const inAttempt = Boolean(reading && ((quizSession && quizSession === reading) || (parkedQuiz && parkedQuiz.reading === reading)));
    exitBtn.classList.toggle('hidden', !inAttempt);
  }
  const button = $('reader-quiz-results');
  button.classList.toggle('hidden', !reading?.quizReviewUrl);
  button.onclick = reading?.quizReviewUrl ? () => openMaterial(reading.quizReviewUrl, '', reading.reference) : null;
}

function decorateQuizResults(content) {
  for (const table of content.querySelectorAll('table')) {
    const panel = table.closest('.resource-block');
    if (!panel) continue;
    panel.classList.add('quiz-results-panel');
    const columns = table.rows[0]?.cells.length || 0;
    table.classList.add(columns > 2 ? 'quiz-results-grid' : 'quiz-results-overview');
    if (columns > 2) {
      const headers = Array.from(table.rows[0].cells).map(cell => cell.textContent.trim());
      const stateColumn = headers.indexOf('Состояние');
      if (stateColumn >= 0) {
        const reviewColumn = headers.indexOf('Просмотр');
        table.classList.add('quiz-attempt-history');
        for (const row of Array.from(table.rows).slice(1)) {
          const cell = row.cells[stateColumn];
          Array.from(row.cells).forEach((entry, index) => { entry.dataset.label = headers[index] || ''; });
          if (!cell || cell.querySelector('a')) continue;
          const status = cell.textContent.trim().match(/^Завершен(?:ы|о)?\s*(.*)$/s);
          if (!status) continue;
          cell.replaceChildren(element('span', 'quiz-attempt-status', 'Завершен'));
          if (status[1]) cell.append(element('small', 'quiz-attempt-detail', status[1].trim()));
        }
        if (reviewColumn >= 0) Array.from(table.rows).forEach(row => row.cells[reviewColumn]?.remove());
      }
    }
    const region = element('div', 'quiz-results-scroll');
    region.tabIndex = 0;
    region.setAttribute('role', 'region');
    region.setAttribute('aria-label', columns > 2 ? 'Таблица попыток' : 'Итоги теста');
    table.before(region);
    region.append(table);
  }
}

function renderTeacher(contact, parent, fallbackAvatar) {
  const form = element('form', 'panel resource-block activity-form');
  const avatarUrl = contact.avatar || fallbackAvatar;
  if (avatarUrl) form.append(teacherPhoto(avatarUrl));
  form.append(element('h2', '', contact.name));
  const open = internalLink(contact.canMessage ? 'Написать сообщение' : 'Открыть переписку', () => {
    showPage('messages');
    openConversation(contact);
  });
  form.append(open);
  if (!contact.canMessage) {
    form.append(element('p', 'muted', 'СДО ограничила отправку этому собеседнику.'));
  } else {
    const field = element('textarea');
    field.required = true;
    field.maxLength = 10000;
    field.setAttribute('aria-label', 'Вопрос преподавателю');
    const status = element('p', 'muted');
    const send = element('button', 'primary', 'Отправить вопрос');
    form.append(field, send, status);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (!field.value.trim()) return;
      if (send.disabled) return;
      const text = field.value;
      send.disabled = true;
      const done = holdUpdate();
      try {
        const api = window.pywebview.api;
        const result = contact.id ? await api.send_message(contact.id, field.value) : await api.send_to_user(contact.userId, field.value);
        if (!result.ok) throw Error(result.error);
        if (field.value === text) field.value = '';
        status.textContent = 'СДО подтвердила отправку.';
      } catch (error) {
        status.textContent = error.message;
      } finally {
        send.disabled = false; updateQuizBanner(); done();
      }
    });
  }
  parent.append(form);
}

function teacherProfileId(url) {
  try {
    const u=new URL(url), ids=u.searchParams.getAll('id');
    if(u.origin==='https://sdo.i-spo.ru' && !u.username && !u.password && !u.hash &&
       u.pathname==='/user/profile.php' && ids.length===1 && /^[1-9]\d{0,15}$/.test(ids[0]) &&
       [...u.searchParams].every(([k,v])=>['id','course','pid'].includes(k) && /^\d{1,16}$/.test(v) && u.searchParams.getAll(k).length===1)) return ids[0];
  } catch {}
  return '';
}
function curriculumTeacher(item) {
  if(item.savedOnly && canCheckSavedTarget(item,'teacher')) return savedTargetLink(item,'teacher');
  if (item.stale || item.savedOnly || !item.teacher_url) return element('span', '', item.teacher);
  return internalLink(item.teacher, () => openReader('teacher', item.teacher, item.teacher_url, item.teacher_avatar));
}

let questionAIPending = false;

function syncQuestionAIButtons(buttons = document.querySelectorAll('[data-question-ai]')) {
  for (const button of buttons) {
    const ready = button.dataset.ready === 'true';
    button.disabled = ready || questionAIPending || submittingWork;
    button.textContent = ready ? 'Подсказки получены' : questionAIPending ? 'Ожидаю ответ…' : 'Режим ИИ';
  }
}

async function withElapsedTime(report, label, request) {
  const started = performance.now();
  const tick = () => {
    const elapsed = Math.floor((performance.now() - started) / 1000);
    report(`${label}… ${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, '0')}`);
  };
  tick();
  const timer = setInterval(tick, 1000);
  try {
    return await request();
  } finally {
    clearInterval(timer);
  }
}

function addStudyButton(parent, title, request, apply, isQuestion = false) {
  const button = element('button', 'ghost study-ai-button', title);
  button.type = 'button';
  if (isQuestion) {
    button.dataset.questionAi = '';
    syncQuestionAIButtons([button]);
  }
  const status = element('p', 'muted study-ai-status');
  status.setAttribute('role', 'status');
  button.onclick = async () => {
    if (!activeReadings().some(activeReading) && forbidNewWork()) return;
    const account = accountVersion;
    const report = message => { if (account === accountVersion) status.textContent = message; };
    if (isQuestion) {
      if (submittingWork || questionAIPending || button.dataset.ready === 'true') return;
      questionAIPending = true;
      syncQuestionAIButtons();
    } else {
      button.disabled = true;
    }
    const done = holdUpdate();
    if (!isQuestion) report('Получаю результат…');
    try {
      const result = await (isQuestion
        ? withElapsedTime(report, 'Gemini готовит ответ', () => request(report))
        : request(report));
      if (account !== accountVersion) return;
      if (!result.ok) throw Error(result.error);
      apply(result.data);
      status.textContent = result.notice || (result.cached ? 'Сохранённая рекомендация ИИ' : 'Рекомендация ИИ');
    } catch (error) {
      if (account === accountVersion) {
        playInterfaceSound('error');
        status.textContent = error.message;
      }
    } finally {
      if (isQuestion) {
        questionAIPending = false;
        syncQuestionAIButtons([button]);
        syncQuestionAIButtons();
      } else {
        button.disabled = button.dataset.summaryReady === 'true';
      }
      done();
    }
  };
  parent.append(button, status);
  return button;
}

function makeActivityWidget(widget) {
  if (widget.kind === 'select') {
    const field = element('div', 'activity-field activity-select-field');
    const input = element('select');
    input.name = widget.name;
    input.autocomplete = 'off';
    input.classList.add('custom-select-native');
    input.tabIndex = -1;
    input.setAttribute('aria-hidden', 'true');
    for (const option of widget.options) {
      const node = element('option', '', option.label);
      node.value = option.value;
      input.append(node);
    }
    input.value = widget.value;
    const caption = element('span', 'activity-select-label', widget.label);
    const wrap = element('div', 'custom-select');
    const trigger = element('button', 'custom-select-trigger');
    trigger.type = 'button';
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    const triggerText = element('span', 'custom-select-value');
    const chevron = element('span', 'custom-select-chevron', '▾');
    chevron.setAttribute('aria-hidden', 'true');
    trigger.append(triggerText, chevron);
    const menu = element('div', 'custom-select-menu hidden');
    menu.setAttribute('role', 'listbox');
    const optionButtons = [];
    const syncTrigger = () => {
      const active = widget.options.find(opt => String(opt.value) === String(input.value));
      const text = active?.label?.trim() || '';
      triggerText.textContent = text || 'Выберите ответ…';
      triggerText.classList.toggle('muted', !text);
      for (const btn of optionButtons) {
        btn.classList.toggle('is-selected', btn.dataset.optionValue === String(input.value));
      }
    };
    for (const option of widget.options) {
      const item = element('button', 'custom-select-option');
      item.type = 'button';
      item.setAttribute('role', 'option');
      item.dataset.optionValue = String(option.value);
      item.dataset.optionText = (option.label || '').trim();
      const textSpan = element('span', 'custom-select-option-text', option.label?.trim() || '—');
      item.append(textSpan);
      item.onclick = () => {
        input.value = option.value;
        syncTrigger();
        closeCustomSelectMenus();
        input.dispatchEvent(new Event('input', {bubbles: true}));
        input.dispatchEvent(new Event('change', {bubbles: true}));
        trigger.focus();
      };
      optionButtons.push(item);
      menu.append(item);
    }
    caption.onclick = event => {
      event.stopPropagation();
      if (!trigger.disabled) trigger.click();
    };
    trigger.onclick = event => {
      event.preventDefault();
      event.stopPropagation();
      if (trigger.disabled) return;
      const willOpen = menu.classList.contains('hidden');
      closeCustomSelectMenus(menu);
      if (willOpen) {
        const scroller = trigger.closest('main.content') || document.documentElement;
        const scrollerRect = scroller.getBoundingClientRect();
        const triggerRect = trigger.getBoundingClientRect();
        const spaceBelow = scrollerRect.bottom - triggerRect.bottom;
        const spaceAbove = triggerRect.top - scrollerRect.top;
        const openUp = spaceBelow < 230 && spaceAbove > spaceBelow;
        menu.classList.toggle('open-up', openUp);
        const avail = Math.floor((openUp ? spaceAbove : spaceBelow) - 14);
        menu.style.maxHeight = Math.max(120, Math.min(240, avail)) + 'px';
        menu.classList.remove('hidden');
        wrap.classList.add('is-open');
        field.classList.add('is-open');
        trigger.setAttribute('aria-expanded', 'true');
      } else {
        closeCustomSelectMenus();
      }
    };
    syncTrigger();
    wrap.append(trigger, menu);
    field.append(caption, input, wrap);
    return field;
  }
  const label = element('label', 'activity-field');
  const input = element(['select', 'textarea'].includes(widget.kind) ? widget.kind : 'input');
  if (input.tagName === 'INPUT') input.type = widget.kind;
  input.name = widget.name;
  input.autocomplete = 'off';
  for (const option of widget.options) {
    const node = element('option', '', option.label);
    node.value = option.value;
    input.append(node);
  }
  input.value = widget.value;
  if (widget.kind === 'radio' || widget.kind === 'checkbox') {
    input.checked = widget.checked;
    if (isClearChoice(widget)) label.classList.add('clear-choice');
    label.classList.add('activity-choice');
    if (widget.kind === 'checkbox' && (/:flagged$/i.test(widget.name) ||
        /отметить вопрос|снять отметку|flag question/i.test(widget.label))) {
      label.classList.add('activity-flag');
      const icon = element('span', 'activity-flag-icon');
      icon.setAttribute('aria-hidden', 'true');
      const text = element('span');
      const sync = () => { text.textContent = input.checked ? 'Вопрос отмечен' : 'Отметить вопрос'; };
      input.addEventListener('change', sync);
      sync();
      label.append(input, icon, text);
      return label;
    }
    const caption = element('span', 'activity-answer-caption');
    if (widget.caption?.length) caption.append(...widget.caption.map(node => renderSourceNode(node)));
    else caption.textContent = widget.label;
    const answer = element('span', 'activity-answer-line');
    if (widget.number) answer.append(element('span', 'activity-answer-number', widget.number));
    answer.append(caption);
    label.append(input, answer);
  } else {
    const cleanLabel = /\{\s*\$[a-zа-яё0-9_]+\s*\}|\$a\b/i.test(widget.label || '')
      ? 'Пропуск'
      : widget.label;
    label.append(element('span', '', cleanLabel), input);
  }
  return label;
}

function requestAssignmentProfile(values) {
  const dialog = element('dialog', 'student-card-dialog');
  const form = element('form');
  form.method = 'dialog';
  form.append(element('h2', '', 'Данные для титула'));
  const inputs = {};
  for (const [key, caption] of Object.entries({name:'ФИО', group:'Группа', specialty:'Специальность'})) {
    const label = element('label', 'activity-field', caption);
    const input = element('input');
    input.value = values[key] || '';
    input.required = true;
    input.maxLength = 250;
    label.append(input);
    form.append(label);
    inputs[key] = input;
  }
  const button = element('button', 'primary', 'Продолжить');
  button.value = 'continue';
  const cancel = element('button', 'ghost', 'Отмена');
  cancel.type = 'button';
  cancel.onclick = () => dialog.close();
  form.append(button, cancel);
  dialog.append(form);
  document.body.append(dialog);
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      const result = dialog.returnValue === 'continue'
        ? Object.fromEntries(Object.entries(inputs).map(([key, input]) => [key, input.value.trim()])) : null;
      dialog.remove();
      resolve(result);
    }, {once: true});
    dialog.showModal();
  });
}

function draftFormat(data, instructions) {
  const formats = (data.allowedExtensions || []).map(ext => ext.toLowerCase());
  if (formats.length && !formats.includes('.docx')) return formats.includes('.pdf') ? 'pdf' : null;
  if (formats.length && !formats.includes('.pdf')) return 'docx';
  const rules = (data.uploadRules || '') + '\n' + instructions;
  const requested = rules.match(/(?:в формате|формат(?: файла| ответа)?|сохраните в|загрузите|прикрепите)\s*[:–-]?\s*(?:файл\s+)?\.?(pdf|docx|word)\b/i);
  return requested?.[1].toLowerCase() === 'pdf' ? 'pdf' : 'docx';
}

function assignmentTopicNumber(title, material = false) {
  const match = String(title || '').match(material
    ? /^\s*(?:тем[аыуе]|topic|unit|lesson)\s*№?\s*(\d+(?:\.\d+)*)(?!\d)/i
    : /(?:тем[аеыу]|topic|unit|lesson)\s*№?\s*(\d+(?:\.\d+)*)(?!\d)/i);
  return match?.[1] || (!material && String(title || '').match(/(?:^|[^\d.])(\d+(?:\.\d+)+)(?!\d)/)?.[1]) || '';
}

function assignmentDraftButton(reading, status, essayForm, output, rules) {
  const format = 'Word';
  const number = assignmentTopicNumber(reading.title);
  const button = element('button', 'ghost', 'Создать черновик ' + format + ' с ИИ');
  button.type = 'button';
  let options = [], matches = [], pick = null;
  function collectOptions() {
    options = (reading.reference?.topics || []).filter(item => {
      if (!assignmentTopicNumber(item.title, true) || !item.url || item.locked) return false;
      try {
        const url = new URL(item.url);
        return url.origin === 'https://sdo.i-spo.ru' && (
          /^\/mod\/(?:page|book|nwresource|resource|gbooks)\/view\.php$/.test(url.pathname) ||
          url.pathname.startsWith('/pluginfile.php/') || url.pathname === '/report/studybook/getpdf.php');
      } catch { return false; }
    });
    matches = number ? options.filter(item => assignmentTopicNumber(item.title, true) === number) : [];
  }
  function refreshDraftState() {
    collectOptions();
    const instructions = reading.assignmentInstructions || '';
    const needPicker = !essayForm && matches.length !== 1 && options.length > 0;
    if (needPicker) {
      if (!pick) {
        pick = element('select');
        pick.setAttribute('aria-label', 'Учебный материал для этой работы');
        pick.onchange = () => { button.disabled = !pick.value || !(reading.assignmentInstructions || ''); };
      }
      const prev = pick.value;
      pick.replaceChildren(new Option('Выберите материал этой работы', ''));
      for (const [i, item] of options.entries()) pick.append(new Option(item.title, String(i)));
      if (prev && Number(prev) < options.length) pick.value = prev;
      button.materialPicker = pick;
    } else {
      pick?.remove();
      pick = null;
      button.materialPicker = null;
    }
    button.disabled = !essayForm && (!instructions || (matches.length !== 1 && !pick?.value));
    button.title = !button.disabled ? '' : !instructions ? 'СДО не передала условие работы. Откройте страницу задания.'
      : pick ? 'Выберите материал этой работы из списка дисциплины.' : 'В дисциплине не найдена доступная пронумерованная учебная тема.';
  }
  function attachActiveDraft() {
    if (!activeDraft || activeDraft.readingUrl !== reading.url || activeDraft.account !== accountVersion) return;
    button.disabled = true;
    activeDraft.button = button;
    activeDraft.statusEl = status;
    if (activeDraft.lastStatus) status.textContent = activeDraft.lastStatus;
    if (activeDraft.cancelBtn && !activeDraft.cancelBtn.isConnected) {
      queueMicrotask(() => {
        if (activeDraft && activeDraft.button === button && button.isConnected && !activeDraft.cancelBtn.isConnected) {
          button.after(activeDraft.cancelBtn);
        }
      });
    }
  }
  refreshDraftState();
  attachActiveDraft();
  button.refreshDraft = () => { refreshDraftState(); attachActiveDraft(); };
  button.onclick = async () => {
    if (activeDraft && activeDraft.readingUrl === reading.url && activeDraft.account === accountVersion) return;
    if (!activeReading(reading) && forbidNewWork()) return;
    collectOptions();
    const instructions = reading.assignmentInstructions || '';
    const source = matches.length === 1 ? matches[0] : pick?.value ? options[Number(pick.value)] : null;
    if (!essayForm && (!source || !instructions)) return;
    const account = accountVersion;
    const topic = source?.title.replace(/^\s*(?:тем[аыуе]|topic|unit|lesson)\s*№?\s*\d+(?:\.\d+)*[. :–-]*/i, '').trim() || source?.title;
    const title = reading.title || 'Задание';
    const courseTitle = reading.reference?.course?.title || reading.course?.title || '';
    const topicNums = options.map(item => assignmentTopicNumber(item.title, true)).filter(Boolean);
    const essayTopics = topicNums.length > 1 ? `Темы ${topicNums[0]}–${topicNums[topicNums.length - 1]}`
      : topicNums.length === 1 ? `Тема ${topicNums[0]}` : title;
    const args = essayForm
      ? [courseTitle, '', title, essayTopics, '',
         essayForm.querySelector('.activity-question-text')?.innerText.trim() || '']
      : [courseTitle, assignmentTopicNumber(source.title, true), topic, source.title, source.url, instructions];
    const draftId = ++draftRequestVersion;
    // Keep draft alive across tab navigation; only explicit cancel, submit, or account change stops it.
    const isCurrentDraft = () => draftId === draftRequestVersion && account === accountVersion;
    button.disabled = true;
    activityRequests += 1;
    const cancelBtn = element('button', 'ghost', 'Отменить');
    cancelBtn.type = 'button';
    const current = {id: draftId, readingUrl: reading.url, account, button, statusEl: status, cancelBtn, lastStatus: ''};
    activeDraft = current;
    const setDraftStatus = message => {
      if (!isCurrentDraft()) return;
      current.lastStatus = message;
      if (current.statusEl?.isConnected) current.statusEl.textContent = message;
    };
    cancelBtn.onclick = () => {
      const targetStatus = current.statusEl;
      cancelPendingDraft();
      if (targetStatus?.isConnected) targetStatus.textContent = 'Создание черновика отменено.';
    };
    button.after(cancelBtn);
    setDraftStatus(essayForm ? 'Готовлю черновик по условию задания…' : 'Открываю материал темы и готовлю черновик…');
    try {
      const api = window.pywebview.api;
      await requireGeminiKey(setDraftStatus);
      if (!isCurrentDraft()) return;
      const generate = (student = null) => withElapsedTime(
        setDraftStatus, 'Gemini готовит черновик ' + format,
        () => api.study_assignment_doc(...args, student, output));
      let result = await generate();
      if (!isCurrentDraft() || result.cancelled) return;
      if (result.profile) {
        setDraftStatus('Уточните данные для титульного листа.');
        const student = await requestAssignmentProfile(result.profile);
        if (!student || !isCurrentDraft()) { setDraftStatus(''); return; }
        result = await generate(student);
        if (!isCurrentDraft() || result.cancelled) return;
      }
      if (!result.ok) throw Error(result.error);
      if (result.saved) playInterfaceSound('ready');
      let message = !result.saved ? 'Сохранение отменено.' : result.opened
        ? 'Черновик Word сохранён и передан на открытие.' : 'Черновик Word сохранён. Откройте файл вручную.';
      if (result.saved && (result.requiresPdf || output === 'pdf')) {
        message += ' Для этого задания нужен PDF: отредактируйте черновик в Word, затем сохраните в PDF и прикрепите вручную.';
      }
      const limit = rules?.match(/pdf[^.\n]{0,100}?не более\s+(\d+)\s+страниц/i);
      if (result.pages && limit && result.pages > Number(limit[1])) {
        message += ' В PDF ' + result.pages + ' стр. Лимит СДО — ' + limit[1] + '. ' +
          (/\.zip/i.test(rules) ? 'Упакуйте PDF в ZIP.' : 'Сократите документ перед отправкой.');
      }
      setDraftStatus(message);
    } catch (error) {
      if (!isCurrentDraft()) return;
      playInterfaceSound('error');
      setDraftStatus(error.message);
    } finally {
      activityRequests -= 1;notifyStudyLane();
      cancelBtn.remove();
      if (current.button) current.button.disabled = false;
      if (activeDraft === current) activeDraft = null;
    }
  };
  return button;
}

let activityRequests = 0;
let activeDraft = null;
let draftRequestVersion = 0;
function cancelPendingDraft() {
  draftRequestVersion += 1;
  if (activeDraft) {
    activeDraft.cancelBtn?.remove();
    if (activeDraft.button) activeDraft.button.disabled = false;
    activeDraft = null;
  }
  window.pywebview?.api?.cancel_assignment_draft?.().catch?.(() => {});
}

let pendingQuizFocus = null;
let quizTimerInterval = null;
let quizDeadlineMs = 0;

function formatQuizCountdown(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  const pad = n => String(n).padStart(2, '0');
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(rem)}` : `${pad(m)}:${pad(rem)}`;
}

function clearQuizTimer() {
  if (quizTimerInterval) { clearInterval(quizTimerInterval); quizTimerInterval = null; }
  quizDeadlineMs = 0;
  document.querySelectorAll('.quiz-timer-badge').forEach(node => node.remove());
}

function updateQuizTimerBadges() {
  if (!quizDeadlineMs) return;
  const left = Math.ceil((quizDeadlineMs - Date.now()) / 1000);
  const text = left <= 0 ? 'Время вышло — отправьте попытку' : 'Осталось: ' + formatQuizCountdown(left);
  document.querySelectorAll('.quiz-timer-badge').forEach(node => {
    node.textContent = text;
    node.classList.toggle('quiz-timer-warn', left > 60 && left <= 300);
    node.classList.toggle('quiz-timer-urgent', left <= 60);
  });
  if (left <= 0 && quizTimerInterval) {
    clearInterval(quizTimerInterval);
    quizTimerInterval = null;
  }
}

function createQuizTimerBadge() {
  const badge = element('div', 'quiz-timer-badge');
  badge.setAttribute('role', 'timer');
  badge.setAttribute('aria-live', 'off');
  const left = Math.ceil((quizDeadlineMs - Date.now()) / 1000);
  badge.textContent = left <= 0 ? 'Время вышло — отправьте попытку' : 'Осталось: ' + formatQuizCountdown(left);
  badge.classList.toggle('quiz-timer-warn', left > 60 && left <= 300);
  badge.classList.toggle('quiz-timer-urgent', left <= 60);
  return badge;
}

function startQuizTimer(seconds) {
  if (quizTimerInterval) clearInterval(quizTimerInterval);
  quizDeadlineMs = Date.now() + seconds * 1000;
  quizTimerInterval = setInterval(updateQuizTimerBadges, 1000);
}

function isPreviousPage(button) {
  return /предыдущая страница|previous page/i.test(button?.textContent || '');
}

function mountQuizPanels() {
  const form = $('reader-content').querySelector('.quiz-work');
  const nodes = [];
  if (form) {
    if (quizDeadlineMs > 0) nodes.push(createQuizTimerBadge());
    nodes.push(form.questionMap);
  }
  $('quiz-map').replaceChildren(...nodes);
  $('quiz-toolbox').replaceChildren(...(form?.aiTools ? [form.aiTools] : []));
  $('reader-layout').classList.toggle('quiz-active', Boolean(form));
  $('reader-layout').classList.toggle('reader-split', Boolean(form || courseReference));
}

function isFinish(button) {
  return /закончить попытку|завершить попытку|finish attempt/i.test(button?.textContent || '');
}

function prepareQuiz(form, controls, data = null, reading = null) {
  const cards = [...controls.querySelectorAll('.activity-question')];
  if (!cards.length) return;
  form.classList.add('quiz-work');
  form.aiTools = controls.querySelector('.study-question-tools');
  const nav = data?.quizNav?.items?.length > cards.length ? data.quizNav : null;
  const map = element('section', 'panel quiz-index');
  form.questionMap = map;
  const grid = element('div', 'quiz-numbers');
  map.append(element('h2', '', 'Вопросы теста'));
  if (nav) {
    map.append(element('small', 'muted quiz-page-meta', `Страница ${nav.currentPage + 1} · Всего вопросов: ${nav.items.length}`));
  }
  map.append(grid, element('small', 'muted', '✓ Есть ответ　 ≠ Расхождение с ИИ　 ⚑ Отмечен'));
  const line = element('div', 'quiz-metrics');
  const position = element('strong');
  const filled = element('span', 'muted');
  line.append(position, filled);
  const progress = element('progress', 'study-progress');
  progress.max = cards.length;
  progress.setAttribute('aria-label', 'Дано ответов на странице');
  controls.prepend(line, progress);
  const footer = element('div', 'quiz-actions');
  const previous = element('button', 'ghost', '← Назад');
  const next = element('button', 'primary', 'Следующий вопрос →');
  const submitters = [...controls.querySelectorAll('button[type=submit]')];
  previous.type = next.type = 'button';
  footer.append(previous, next, ...submitters);
  controls.append(footer);
  let current = 0;
  const buttons = new Array(cards.length);
  async function jumpToRemote(item, sourceButton = null) {
    if (submittingWork || controls.disabled || !data?.token || !window.pywebview?.api?.quiz_jump_page) return;
    if (questionAIPending) {
      const msg = form.querySelector('.study-ai-status') || form.querySelector('[role=status]');
      if (msg) msg.textContent = 'Дождитесь ответа Gemini перед переходом к другому вопросу.';
      return;
    }
    const values = Object.fromEntries(new FormData(form));
    const version = readerVersion;
    const navButtons = [...grid.querySelectorAll('button')];
    const previousDisabled = navButtons.map(btn => btn.disabled);
    const readerStatusEl = $('reader-status');
    const previousReaderStatus = readerStatusEl ? readerStatusEl.textContent : '';
    const formStatus = form.querySelector('[role=status]');
    const previousFormStatus = formStatus ? formStatus.textContent : '';
    const jumpMessage = `Сохраняю ответ и перехожу к вопросу ${item.label}…`;
    closeCustomSelectMenus();
    submittingWork = true;
    activityRequests += 1;
    if (reading) reading.pendingTransfer = true;
    controls.disabled = true;
    navButtons.forEach(btn => { btn.disabled = true; });
    if (sourceButton) {
      sourceButton.classList.add('is-loading');
      sourceButton.setAttribute('aria-busy', 'true');
    }
    if (readerStatusEl) readerStatusEl.textContent = jumpMessage;
    if (formStatus) formStatus.textContent = jumpMessage;
    try {
      const result = await window.pywebview.api.quiz_jump_page(data.token, item.page, values);
      if (version !== readerVersion) return;
      if (!result?.ok) throw Error(result?.error || 'Не удалось перейти к странице.');
      pendingQuizFocus = {page: item.page, index: item.pageIndex || 0};
      if (reading) { reading.dirtyAnswer = false; paintReader(result.data, reading); }
      document.querySelector('main.content').scrollTop = 0;
    } catch (error) {
      if (version === readerVersion) {
        showMessage(error.message);
        if (readerStatusEl) readerStatusEl.textContent = error.message;
        if (formStatus) formStatus.textContent = error.message;
        controls.disabled = false;
        navButtons.forEach((btn, i) => { btn.disabled = previousDisabled[i]; });
      }
    } finally {
      if (sourceButton) {
        sourceButton.classList.remove('is-loading');
        sourceButton.removeAttribute('aria-busy');
      }
      if (version === readerVersion && controls.disabled && !reading?.pendingTransfer) {
        navButtons.forEach((btn, i) => { btn.disabled = previousDisabled[i]; });
      }
      if (readerStatusEl && readerStatusEl.textContent === jumpMessage && version === readerVersion) {
        readerStatusEl.textContent = previousReaderStatus;
      }
      if (formStatus && formStatus.textContent === jumpMessage && version === readerVersion) {
        formStatus.textContent = previousFormStatus;
      }
      activityRequests -= 1;
      if (reading) reading.pendingTransfer = false;
      submittingWork = false;
      syncQuestionAIButtons();
      drainProgress();
      queueUpdateSync();
    }
  }
  cards.forEach(card => {
    const flag = card.querySelector('.activity-flag');
    if (flag) card.prepend(flag);
    const choices = card.querySelectorAll('.activity-choice:not(.activity-flag)');
    if (choices.length) {
      const hint = card.querySelector('.activity-choice:not(.activity-flag) input[type=checkbox]')
        ? 'Выберите один или несколько вариантов' : 'Выберите один вариант';
      card.querySelector('.activity-question-text')?.after(element('small', 'muted quiz-hint', hint));
    }
  });
  if (nav) {
    let localIndex = 0;
    for (const item of nav.items) {
      const button = element('button', item.onPage ? '' : 'other-page', item.label);
      button.type = 'button';
      if (item.onPage && localIndex < cards.length) {
        const i = localIndex++;
        buttons[i] = button;
        button.onclick = () => select(i);
      } else {
        if (item.answered) button.classList.add('answered');
        if (item.flagged) button.classList.add('flagged');
        button.setAttribute('aria-label', 'Вопрос ' + item.label + (item.answered ? ', есть ответ' : ', нет ответа') + (item.flagged ? ', отмечен' : '') + (item.blocked ? ', недоступен' : ', другая страница'));
        if (item.blocked) {
          button.disabled = true;
          button.title = 'Последовательная навигация: переходите через «Следующая страница»';
        } else {
          button.title = `Перейти к вопросу ${item.label} (ответы на текущей странице сохранятся)`;
          button.onclick = () => jumpToRemote(item, button);
        }
      }
      grid.append(button);
    }
    for (let i = localIndex; i < cards.length; i++) {
      const button = element('button', '', i + 1);
      button.type = 'button';
      button.onclick = () => select(i);
      buttons[i] = button;
      grid.append(button);
    }
  } else {
    cards.forEach((_, i) => {
      const button = element('button', '', i + 1);
      button.type = 'button';
      button.onclick = () => select(i);
      buttons[i] = button;
      grid.append(button);
    });
  }
  function isCardAnswered(card) {
    const selects = [...card.querySelectorAll('select')].filter(el => !el.closest('.activity-flag,.clear-choice'));
    const others = [...card.querySelectorAll('input,textarea')].filter(el => !el.closest('.activity-flag,.clear-choice'));
    const allSelectsFilled = selects.length > 0 && selects.every(el => el.value.trim() && el.value !== '0');
    const anyOtherFilled = others.some(el => ['checkbox','radio'].includes(el.type) ? el.checked : Boolean(el.value.trim()));
    return selects.length ? (allSelectsFilled && (others.length === 0 || !others.some(el => el.type === 'text' || el.tagName === 'TEXTAREA') || others.every(el => !['text','textarea'].includes(el.type) && el.tagName !== 'TEXTAREA' || el.value.trim()))) : anyOtherFilled;
  }
  function update() {
    let count = 0;
    const answeredOnPage = [];
    cards.forEach((card, i) => {
      const marked = Boolean(card.querySelector('.activity-flag input:checked'));
      const answered = isCardAnswered(card);
      answeredOnPage.push(answered);
      if (answered) count++;
      const button = buttons[i];
      if (!button) return;
      const choiceDiffers = [...card.querySelectorAll('.activity-choice:not(.activity-flag,.clear-choice)')].some(choice =>
        choice.querySelector('input').checked !== choice.classList.contains('study-ai-suggested'));
      const selectDiffers = [...card.querySelectorAll('.activity-select-field')].some(field => {
        if (!field.querySelector('.custom-select-option.study-ai-suggested')) return false;
        const selected = field.querySelector('.custom-select-option.is-selected');
        return Boolean(selected && !selected.classList.contains('study-ai-suggested'));
      });
      const differs = answered && Boolean(card.querySelector('.study-ai-suggested')) && (choiceDiffers || selectDiffers);
      button.classList.toggle('answered', answered && !differs);
      button.classList.toggle('differs', Boolean(differs));
      button.classList.toggle('flagged', marked);
      button.setAttribute('aria-current', i === current ? 'step' : 'false');
      button.setAttribute('aria-label', 'Вопрос ' + button.textContent + (differs ? ', расхождение с ИИ' : answered ? ', есть ответ' : ', нет ответа') + (marked ? ', отмечен' : ''));
    });
    if (nav && cards.length === 1) {
      let localIdx = 0;
      const totalGlobal = nav.items.length;
      const answeredGlobal = nav.items.filter(it => it.onPage ? answeredOnPage[localIdx++] : it.answered).length;
      progress.max = totalGlobal;
      progress.value = answeredGlobal;
      filled.textContent = `Отвечено ${answeredGlobal} из ${totalGlobal}`;
    } else {
      progress.max = cards.length;
      progress.value = count;
      filled.textContent = `Отвечено ${count} из ${cards.length}` + (nav ? ' на странице' : '');
    }
  }
  function select(index, focus = true) {
    if (controls.disabled || !cards[index]) return;
    closeCustomSelectMenus();
    current = index;
    cards.forEach((card, i) => card.classList.toggle('hidden', i !== index));
    previous.disabled = !index;
    next.classList.toggle('hidden', index === cards.length - 1);
    submitters.forEach(button => {
      const show = isFinish(button) || (isPreviousPage(button) ? index === 0 : index === cards.length - 1);
      button.classList.toggle('hidden', !show);
    });
    const activeItem = nav?.items?.find(it => it.onPage && (it.pageIndex || 0) === index);
    position.textContent = (nav && cards.length === 1 && activeItem)
      ? `Вопрос ${activeItem.label} из ${nav.items.length}`
      : `Вопрос ${index + 1} из ${cards.length}` + (nav ? ` (стр. ${nav.currentPage + 1})` : '');
    update();
    if (focus) {
      cards[index].tabIndex = -1;
      cards[index].focus({preventScroll:true});
      form.scrollIntoView({block:'start'});
    }
  }
  previous.onclick = () => select(current - 1);
  next.onclick = () => select(current + 1);
  form.addEventListener('input', update);
  form.addEventListener('suggestions', update);
  form.addEventListener('submit', event => {
    if (current < cards.length - 1 && !isFinish(event.submitter) && !isPreviousPage(event.submitter)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      select(current + 1);
    }
  });
  let startIndex = 0;
  if (pendingQuizFocus && (!nav || pendingQuizFocus.page === nav.currentPage) && cards[pendingQuizFocus.index]) {
    startIndex = pendingQuizFocus.index;
  }
  pendingQuizFocus = null;
  select(startIndex, false);
}

function isClearChoice(widget) {
  return widget.kind === 'radio' && (String(widget.value) === '-1' ||
    /^(очистить мой выбор|сбросить выбор|clear my choice)$/i.test((widget.label || '').trim()));
}

function quizChoice(widget) {
  return ['radio','checkbox'].includes(widget.kind) && !isClearChoice(widget) && !/:flagged$/i.test(widget.name)
    && !/отметить вопрос|снять отметку|flag question/i.test(widget.label);
}

function quizSelect(widget) {
  return widget.kind === 'select' && !isClearChoice(widget) && !/:flagged$/i.test(widget.name)
    && (widget.options || []).filter(o => o.label?.trim()).length >= 2;
}

function targetText(node) {
  return typeof node === 'string' ? node : (node?.children || []).map(targetText).join('');
}

function isQuestionContentImage(src) {
  if (!src || typeof src !== 'string') return false;
  if (/^data:image\/(?:png|jpe?g|webp|gif);base64,/i.test(src)) return src.length <= 6_000_000;
  if (!src.startsWith('https://sdo.i-spo.ru/')) return false;
  return !/\/theme\/image\.php\/|\/unflagged\b|\/flagged\b/i.test(src);
}

function collectNodeImages(node, out = []) {
  if (!node || typeof node !== 'object') return out;
  if (node.tag === 'img' && isQuestionContentImage(node.attrs?.src)) {
    if (!out.includes(node.attrs.src)) out.push(node.attrs.src);
  }
  for (const child of node.children || []) collectNodeImages(child, out);
  return out;
}

function collectTableImages(node, out = []) {
  if (!node || typeof node !== 'object') return out;
  if (node.tag === 'table') return collectNodeImages(node, out);
  for (const child of node.children || []) collectTableImages(child, out);
  return out;
}

function otherQuizQuestions(group, startId) {
  const text = targetText(group.content).trim();
  const qImages = collectNodeImages(group.content).slice(0, 10);
  const options = group.widgets.filter(quizChoice);
  if (options.length >= 2) {
    return [{id: startId, question: text, multiple: options.every(o => o.kind === 'checkbox'),
      ...(qImages.length ? {images: qImages} : {}),
      options: options.map((o, index) => ({id: index, text: (o.caption?.length ? o.caption.map(targetText).join('') : o.label).trim()}))}];
  }
  const selects = group.widgets.filter(quizSelect);
  if (selects.length) {
    const tImages = collectTableImages(group.content);
    const pairEach = tImages.length === selects.length && selects.length >= 2;
    return selects.map((widget, index) => {
      const imgs = pairEach ? [tImages[index]] : qImages;
      return {
        id: startId + index,
        question: text + '\n\n[Выпадающий список: ' + (pairEach ? ('Картинка ' + (index + 1)) : (widget.label || ('Пропуск ' + (index + 1)))) + ']',
        multiple: false,
        ...(imgs.length ? {images: imgs} : {}),
        options: widget.options.filter(o => o.label?.trim()).map((o, optId) => ({id: optId, text: o.label.trim()})),
      };
    });
  }
  const inputs = group.widgets.filter(w => w.kind === 'text' || w.kind === 'number');
  if (text && inputs.length >= 1) {
    return inputs.map((widget, index) => ({
      id: startId + index,
      question: inputs.length === 1 ? text : text + '\n\n[Поле ввода: ' + (widget.label || ('Пропуск ' + (index + 1))) + ']',
      multiple: false,
      answerType: 'text',
      ...(qImages.length ? {images: qImages} : {}),
      options: [],
    }));
  }
  return [];
}

function renderActivityForm(data, reading) {
  const form = element('form', 'panel resource-block activity-form');
  const controls = element('fieldset');
  const status = element('p', 'muted');
  status.setAttribute('role', 'status');
  let files = [];
  reading.editableWork = true;
  form.addEventListener('input', event => {
    // The local topic/profile pickers are not answers and should not park an
    // empty assignment after its generated file has been safely saved.
    if (event.target.matches('input[name], select[name], textarea[name]')) {
      reading.workSaved = false; reading.dirtyAnswer = true;
    }
  });
  const upload = data.upload && !new URL(reading.url).pathname.startsWith('/mod/quiz/');
  const quizUpload = data.upload && !upload;
  const essay = quizUpload && data.groups.length === 1 && data.groups[0].question;
  const actions = upload || essay ? element('div', 'answer-actions') : controls;
  const hasTextWidgets = data.groups.some(group => group.widgets.some(w => !/:flagged$/.test(w.name) && ['textarea', 'text', 'number'].includes(w.kind)));
  const answerMissing = () => {
    if (!data.upload) return false;
    if (files.length > 0 || data.existingCount > 0) return false;
    if (hasTextWidgets) {
      return ![...controls.querySelectorAll('textarea[name], input[type=text][name], input[type=number][name]')]
        .some(input => !/:flagged$/.test(input.name) && input.value.trim().length > 0);
    }
    return true;
  };
  let refreshFiles = null;
  let full = data.upload && data.maxFiles > 0 && data.existingCount >= data.maxFiles;
  const attachment = document.createDocumentFragment();
  if (data.upload) {
    const heading = element('div', 'answer-heading');
    heading.append(element('h2', '', 'Ваш ответ'));
    const badge = element('span', 'answer-state');
    heading.append(badge);
    attachment.append(heading);
    const formats = data.allowedExtensions || [];
    const limits = [];
    if (formats.length) limits.push('Допустимые форматы ' + formats.join(', '));
    if (data.maxFiles > 0) limits.push(data.maxFiles === 1 ? 'Один файл' : 'Максимум файлов — ' + data.maxFiles);
    if (data.maxBytes > 0) limits.push(data.maxBytes >= 1073741824 ? 'До ' + (data.maxBytes / 1073741824).toLocaleString('ru-RU') + ' ГБ' : 'До ' + (data.maxBytes / 1048576).toLocaleString('ru-RU') + ' МБ');
    if (limits.length) attachment.append(element('strong', 'upload-limits', limits.join(' · ')));
    if (data.uploadRules) attachment.append(element('p', 'upload-rules', data.uploadRules));
    const existingBox = element('div', 'existing-attachments');
    attachment.append(existingBox);
    function row(kind, symbol, title, caption, button) {
      const box = element('div', 'answer-row ' + kind);
      const icon = element('span', 'answer-icon', symbol);
      icon.setAttribute('aria-hidden', 'true');
      const details = element('div', 'answer-details');
      details.append(title, caption);
      box.append(icon, details, button);
      attachment.append(box);
      return box;
    }
    const output = draftFormat(data, essay ? targetText(data.groups[0].content) : $('reader-content').innerText);
    if ((upload || essay) && output) {
      form.classList.add('assignment-answer');
      const draft = assignmentDraftButton(reading, status, essay ? form : null, output, data.uploadRules);
      draft.textContent = 'Создать черновик';
      const draftCaption = element('small', '', draft.disabled ? draft.title : output === 'pdf' ? 'Для этого задания нужен PDF. Создам черновик Word (.docx): отредактируйте его, сохраните в PDF и прикрепите вручную.' : essay ? 'Gemini подготовит файл по условию задания. Проверьте его и прикрепите вручную.' :
        'Gemini получит условие и учебный материал: текст, Word (.docx) или PDF. Проверьте черновик и прикрепите его вручную.');
      const draftRow = row('answer-draft', '✧', element('strong', '', 'Черновик Word с ИИ'),
        draftCaption, draft);
      const draftDetails = draftRow.querySelector('.answer-details');
      if (draft.materialPicker) draftDetails.append(draft.materialPicker);
      reading._refreshDraftControls = () => {
        draft.refreshDraft?.();
        if (draft.materialPicker && !draft.materialPicker.isConnected) draftDetails.append(draft.materialPicker);
        draftCaption.textContent = draft.disabled ? draft.title : output === 'pdf' ? 'Для этого задания нужен PDF. Создам черновик Word (.docx): отредактируйте его, сохраните в PDF и прикрепите вручную.' : essay ? 'Gemini подготовит файл по условию задания. Проверьте его и прикрепите вручную.' :
          'Gemini получит условие и учебный материал: текст, Word (.docx) или PDF. Проверьте черновик и прикрепите его вручную.';
      };
      actions.append(element('small', '', essay ? 'Проверьте вложение перед завершением попытки' : !hasTextWidgets ? 'В СДО уйдёт только прикреплённый файл' : 'Проверьте ответ перед сохранением в СДО'));
    }
    const pick = element('button', 'ghost', 'Прикрепить файл');
    pick.type = 'button';
    pick.disabled = full;
    const remove = element('button', 'ghost hidden', '×');
    remove.type = 'button';
    remove.title = 'Отменить выбор файла';
    remove.setAttribute('aria-label', remove.title);
    const selection = element('strong');
    const hint = element('small');
    row('answer-file', '▤', selection, hint, pick).append(remove);
    function renderExistingFiles() {
      existingBox.replaceChildren();
      if (!data.existingCount) return;
      const list = Array.isArray(data.existingFiles) ? data.existingFiles : [];
      if (!list.length) {
        existingBox.append(element('p', 'muted', 'На СДО уже есть вложения.'));
        return;
      }
      const canDelete = typeof window.pywebview?.api?.activity_delete_file === 'function';
      for (const name of list) {
        const line = element('div', 'existing-attachment-row');
        line.append(element('span', 'muted', name));
        if (canDelete) {
          const del = element('button', 'ghost', 'Удалить');
          del.type = 'button';
          del.onclick = async () => {
            if (!window.confirm('Удалить вложение «' + name + '» из СДО?')) return;
            controls.disabled = true;
            status.textContent = 'Удаляю вложение…';
            try {
              const result = await window.pywebview.api.activity_delete_file(data.token, name);
              if (!result.ok) throw Error(result.error);
              data.existingFiles = result.data.existingFiles;
              data.existingCount = result.data.existingCount;
              full = data.maxFiles > 0 && data.existingCount >= data.maxFiles;
              pick.disabled = full;
              reading.dirtyAnswer = true; reading.workSaved = false;
              status.textContent = 'Вложение удалено.';
              renderExistingFiles();
              refreshFiles();
            } catch (error) {
              status.textContent = error.message;
            } finally {
              controls.disabled = false;
            }
          };
          line.append(del);
        }
        existingBox.append(line);
      }
    }
    refreshFiles = (sizes = []) => {
      const chosen = files.length > 0;
      badge.textContent = chosen ? 'Выбрано на компьютере' : data.existingCount ? 'Есть вложения в СДО' : 'Ещё не отправлен';
      selection.textContent = chosen ? files.join(', ') : full ? 'Лимит вложений достигнут' : 'Файл не выбран';
      const size = sizes.length && sizes.every(Number.isFinite) ? Math.ceil(sizes.reduce((a,b) => a+b, 0) / 1024) + ' КБ · ' : '';
      hint.textContent = chosen ? size + 'Выбрано файлов: ' + files.length : full ? 'Удалите старое вложение для замены' : 'Прикрепите готовый ответ с компьютера';
      pick.textContent = chosen ? 'Заменить' : 'Прикрепить файл';
      pick.disabled = full;
      remove.classList.toggle('hidden', !chosen);
      const missing = answerMissing();
      for (const button of actions.querySelectorAll('button[type=submit]')) button.disabled = missing && !(quizUpload && isFinish(button));
    };
    renderExistingFiles();
    refreshFiles();
    pick.onclick = async () => {
      if (!activeReading(reading) && forbidNewWork()) return;
      try {
        reading.pendingTransfer = true;
        activityRequests += 1;
        controls.disabled = true;
        const result = await window.pywebview.api.activity_pick(data.token);
        if (!result.ok) throw Error(result.error);
        if (result.names) {
          status.textContent = '';
          files = result.names;
          if (files.length) {reading.workSaved = false; reading.dirtyAnswer = true;}
          refreshFiles(result.sizes);
        }
      } catch (error) {
        status.textContent = error.message;
      } finally {
        controls.disabled = false;
        activityRequests -= 1; reading.pendingTransfer=false; queueUpdateSync();
      }
    };
    remove.onclick = () => {
      files = [];
      refreshFiles();
    };
  }
  if (!quizUpload) controls.append(attachment);
  const quizQuestions = [];
  for (const group of data.groups) {
    const target = group.question ? element('section', 'activity-question') : controls;
    if (group.content) {
      if (group.question) {
        const question = element('div', 'activity-question-text');
        question.append(renderSourceNode(group.content));
        target.append(question);
      } else target.append(renderSourceNode(group.content));
    }
    const choices = [];
    const selects = [];
    const textInputs = [];
    for (const widget of group.widgets) {
      const control = makeActivityWidget(widget);
      if (essay && control.classList.contains("activity-flag")) continue;
      target.append(control);
      if (group.question && quizChoice(widget)) {
        choices.push({control, kind: widget.kind, text: control.querySelector('.activity-answer-caption')?.textContent.trim()});
      } else if (group.question && quizSelect(widget)) {
        const opts = widget.options.filter(o => o.label?.trim()).map(o => ({text: o.label.trim(), value: o.value}));
        selects.push({control, label: widget.label || ('Пропуск ' + (selects.length + 1)), options: opts});
      } else if (group.question && (widget.kind === 'text' || widget.kind === 'number')) {
        textInputs.push({control, kind: widget.kind, label: widget.label || ('Пропуск ' + (textInputs.length + 1))});
      }
    }
    const questionText = target.querySelector('.activity-question-text');
    const baseText = questionText?.textContent.trim() || '';
    const qImages = [...(questionText?.querySelectorAll('img') || [])]
      .map(img => img.getAttribute('src') || '')
      .filter(isQuestionContentImage)
      .filter((src, i, arr) => arr.indexOf(src) === i)
      .slice(0, 10);
    if (group.question && baseText && choices.length > 1 && choices.every(choice => choice.text)) {
      quizQuestions.push({question: baseText, choices, images: qImages});
    } else if (group.question && baseText && selects.length) {
      const table = questionText?.querySelector('table');
      const tableImgs = [...(table?.querySelectorAll('img') || [])]
        .filter(img => isQuestionContentImage(img.getAttribute('src') || ''));
      const pairEach = Boolean(table && tableImgs.length === selects.length && selects.length >= 2);
      if (pairEach) {
        const gridWrap = element('div', 'quiz-image-pairs');
        selects.forEach((sel, idx) => {
          const card = element('div', 'quiz-image-pair');
          const img = tableImgs[idx].cloneNode(true);
          img.loading = 'eager';
          const markWide = () => {
            if (img.naturalWidth > 650 && img.naturalHeight > 0 && img.naturalWidth / img.naturalHeight > 1.7) {
              card.classList.add('is-wide');
            }
          };
          if (img.complete) markWide(); else img.addEventListener('load', markWide, {once: true});
          const lbl = sel.control.querySelector('.activity-select-label');
          if (lbl) lbl.textContent = `Картинка ${idx + 1}`;
          card.append(img, sel.control);
          gridWrap.append(card);
        });
        table.replaceWith(gridWrap);
      }
      selects.forEach((sel, idx) => {
        const imgs = pairEach ? [tableImgs[idx].getAttribute('src')] : qImages;
        quizQuestions.push({
          question: baseText + '\n\n[Выпадающий список: ' + (pairEach ? ('Картинка ' + (idx + 1)) : sel.label) + ']',
          selectControl: sel.control,
          images: imgs,
          choices: sel.options.map(o => ({control: sel.control, kind: 'select-option', text: o.text})),
        });
      });
    } else if (group.question && baseText && !choices.length && !selects.length && textInputs.length >= 1) {
      textInputs.forEach((entry, idx) => {
        quizQuestions.push({
          question: textInputs.length === 1 ? baseText : baseText + '\n\n[Поле ввода: ' + (entry.label || ('Пропуск ' + (idx + 1))) + ']',
          inputControl: entry.control,
          answerType: 'text',
          images: qImages,
          choices: [],
        });
      });
    }
    if (group.question) controls.append(target);
  }
  if (quizQuestions.length) {
    const tools = element('div', 'study-question-tools');
    controls.prepend(tools);
    const url = new URL(reading.originalUrl || reading.url);
    const quizId = url.searchParams.get('cmid') || url.searchParams.get('id') || url.searchParams.get('attempt') || '';
    const questions = quizQuestions.map(({question, choices, answerType, images}, id) => ({
      id, question,
      multiple: choices.length > 0 && choices.every(choice => choice.kind === 'checkbox'),
      ...(answerType ? {answerType} : {}),
      ...(images?.length ? {images} : {}),
      options: choices.map(({text}, optionId) => ({id: optionId, text})),
    }));
    const moduleId = url.searchParams.get('cmid') || url.searchParams.get('id');
    const legacyScope = moduleId ? 'module:' + url.pathname.split('/')[2] + ':' + moduleId
      : url.pathname + ':' + (url.searchParams.get('attempt') || '');
    let keyChange = Promise.resolve();
    const getAnswers = async (cachedOnly = false) => {
      const api = window.pywebview.api;
      const all = [...questions];
      if (cachedOnly) {
        const local = await api.study_ai('quiz:' + quizId, {questions, legacyScope}, true);
        if (!local.ok || local.data.length !== questions.length) return local;
      }
      await keyChange;
      if (!cachedOnly) await requireGeminiKey(message => {
        tools.querySelector('.study-ai-status').textContent = message;
      });
      const pages = await api.quiz_pages(data.token);
      if (!pages.ok) return pages;
      for (const group of pages.data) {
        for (const item of otherQuizQuestions(group, all.length)) all.push(item);
      }
      if (!questions.length || all.some(q => !q.question || (q.answerType !== 'text' && (q.options.length < 2 || q.options.some(o => !o.text))))) {
        throw Error('Не все вопросы имеют текст и варианты. Неполный тест не отправлен.');
      }
      if (submittingWork || (!form.isConnected && !parkedQuiz?.body.includes(form))) throw Error('Попытка изменилась.');
      const result = await api.study_ai('quiz:' + quizId, {questions: all, legacyScope}, cachedOnly);
      if (result.ok) result.complete = result.data.length === all.length && result.data.every(a => a.optionIds.length || (a.text || '').trim());
      return result;
    };
    const applyAnswers = answers => {
      for (const {questionId, optionIds, text} of answers) {
        const entry = quizQuestions[questionId];
        if (!entry) continue;
        if (entry.inputControl) {
          entry.inputControl.querySelector('.quiz-ai-text-hint')?.remove();
          const suggested = (text || '').trim();
          if (suggested) {
            const hint = element('div', 'quiz-ai-text-hint');
            hint.append(element('small', 'quiz-ai-label', 'Подсказка ИИ: ' + suggested));
            const input = entry.inputControl.querySelector('input');
            if (input) {
              const fill = element('button', 'ghost quiz-ai-fill', 'Вставить');
              fill.type = 'button';
              fill.onclick = () => {
                input.value = suggested;
                input.dispatchEvent(new Event('input', {bubbles: true}));
                input.dispatchEvent(new Event('change', {bubbles: true}));
              };
              hint.append(fill);
            }
            entry.inputControl.append(hint);
          }
          continue;
        }
        if (entry.selectControl) {
          const suggestedTexts = new Set(optionIds.map(id => entry.choices[id]?.text).filter(Boolean));
          const trigger = entry.selectControl.querySelector('.custom-select-trigger');
          trigger?.classList.toggle('has-ai-hint', suggestedTexts.size > 0);
          entry.selectControl.classList.remove('study-ai-suggested');
          entry.selectControl.querySelectorAll('.custom-select-option').forEach(optBtn => {
            const suggested = suggestedTexts.has(optBtn.dataset.optionText || '');
            optBtn.classList.toggle('study-ai-suggested', suggested);
            optBtn.querySelector('.quiz-ai-label')?.remove();
            if (suggested) optBtn.append(element('small', 'quiz-ai-label', 'Подсказка ИИ'));
          });
          continue;
        }
        entry.choices.forEach(({control}, id) => {
          const suggested = optionIds.includes(id);
          control.classList.toggle('study-ai-suggested', suggested);
          control.querySelector('.quiz-ai-label')?.remove();
          if (suggested) control.append(element('small', 'quiz-ai-label', 'Подсказка ИИ'));
        });
      }
      form.dispatchEvent(new Event('suggestions'));
    };
    const aiButton = addStudyButton(tools, 'Режим ИИ', () => getAnswers(), answers => {
      applyAnswers(answers);
      if (answers.length && answers.every(answer => answer.optionIds.length || (answer.text || '').trim())) aiButton.dataset.ready = 'true';
    }, true);
    const account = element('label', 'study-ai-account hidden', 'Ключ ИИ ');
    const select = element('select');
    account.append(select);
    const accountStatus = element('small', 'muted');
    accountStatus.setAttribute('role', 'status');
    tools.prepend(account, accountStatus);
    const refreshAccounts = async () => {
      const state = await window.pywebview.api.study_ai_settings();
      const profiles = state.profiles.filter(profile => profile.mode === 'gemini');
      paintAIProfiles(select, profiles, state.active);
      account.classList.toggle('hidden', !profiles.length);
    };
    select.onchange = () => {
      keyChange = changeAccount();
    };
    const changeAccount = async () => {
      select.disabled = true;
      try {
        const result = await window.pywebview.api.manage_study_ai_keys('select', select.value);
        if (!result.ok) throw Error(result.error);
        accountStatus.textContent = 'Ключ переключён.';
      } catch (error) {
        accountStatus.textContent = error.message;
      } finally {
        await refreshAccounts().catch(() => { select.disabled = false; });
      }
    };
    select.addEventListener('refresh-ai-profiles', () => refreshAccounts().catch(() => {}));
    refreshAccounts().catch(() => {});
    getAnswers(true).then(result => {
      if (!result.ok || !result.data.length) return;
      const status = tools.querySelector('.study-ai-status');
      if (status.textContent) return;
      applyAnswers(result.data);
      const count = result.data.filter(answer => answer.questionId < questions.length && (answer.optionIds.length || (answer.text || '').trim())).length;
      if (result.complete) {
        aiButton.dataset.ready = 'true';
        syncQuestionAIButtons([aiButton]);
      }
      if (count) {
        const hasSelects = quizQuestions.some(q => q.selectControl);
        status.textContent = hasSelects
          ? `Подсказки для страницы: ${count} из ${questions.length}.`
          : `Сохранённые рекомендации: ${count} из ${questions.length}.`;
      }
    }).catch(() => {});
  }
  if (quizUpload) controls.append(attachment);
  for (const [index, text] of data.buttons.entries()) {
    const button = element('button', 'primary', text);
    button.type = 'submit';
    button.value = String(index);
    if (upload && /^сохранить$/i.test(text)) button.textContent = 'Сохранить в СДО →';
    button.disabled = answerMissing() && !(quizUpload && isFinish(button));
    actions.append(button);
  }
  if (upload || essay) controls.append(actions);
  if (hasTextWidgets && refreshFiles) {
    form.addEventListener('input', () => { if (!controls.disabled) refreshFiles(); });
    refreshFiles();
  }
  form.append(controls, status);
  if ((!quizUpload || data.groups.length > 1) && new URL(reading.url).pathname.startsWith('/mod/quiz/')) prepareQuiz(form, controls, data, reading);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if(submittingWork || controls.disabled) return;
    if ((updateRequired() || updateInstalling) && !activeReading(reading) && !quizSession) {
      forbidNewWork(); return;
    }
    if (answerMissing() && !(quizUpload && isFinish(event.submitter))) {
      status.textContent = hasTextWidgets ? 'Введите текст ответа или прикрепите файл.' : 'Выберите файл для ответа.';
      return;
    }
    if (quizUpload && !files.length && !data.existingCount &&
        isFinish(event.submitter) &&
        !window.confirm('Файл не прикреплён. Перейти к завершению попытки без файла?')) return;
    if (!quizUpload && !data.confirm && isFinish(event.submitter) &&
        !window.confirm('Перейти к завершению попытки? Проверьте, на все ли вопросы вы ответили.')) return;
    if (data.confirm && !window.confirm(event.submitter.textContent + '?')) return;
    const index = Number(event.submitter?.value || 0);
    const values = Object.fromEntries(new FormData(form));
    const version = readerVersion;
    const isQuiz = quizSession === reading || new URL(reading.url).pathname.startsWith('/mod/quiz/');
    submittingWork=true;if(isQuiz) syncQuestionAIButtons();
    cancelPendingDraft();
    closeCustomSelectMenus();
    activityRequests += 1; reading.pendingTransfer=true;
    controls.disabled = true;
    status.textContent = files.length ? 'Загружаю файл и сохраняю ответ…' : 'Отправляю данные в СДО…';
    try {
      const result = await window.pywebview.api.activity_submit(data.token, index, values, Boolean(files.length));
      if (version !== readerVersion) return;
      if (!result.ok) {
        const err = Error(result.error);
        err.recoverable = result.recoverable === true;
        throw err;
      }
      const wasAttempt = quizSession === reading;
      reading.dirtyAnswer = false; pausedDrafts.delete(reading); updateQuizBanner();
      reading.attemptFinished = Boolean(result.data.attemptCompleted);
      // A 200 that returned an editable assignment again (e.g. validation
      // feedback) is not proof that the submitted work has finished.
      const stillEditing = !isQuiz && result.data.forms?.some(f => f.upload ||
        f.groups?.some(g => g.widgets?.some(w=>!['hidden','submit'].includes(w.kind))));
      reading.workSaved = !stillEditing;
      paintReader(result.data, reading);
      const key = courseKey(reading.reference?.course?.url);
      if (key && !quizSession && (!result.data.notice || result.data.attemptCompleted)) dirtyProgress.add(key);
      if (!isQuiz && data.upload) playInterfaceSound('confirm');
      if (isQuiz && !wasAttempt && quizSession === reading) playInterfaceSound('start');
      if (isQuiz && wasAttempt && !quizSession && !result.data.notice) playInterfaceSound('finish');
      $('reader-status').textContent = result.data.notice || 'СДО подтвердила действие.';
      document.querySelector('main.content').scrollTop = 0;
    } catch (error) {
      if (version !== readerVersion) return;
      if (error.recoverable) {
        status.textContent = error.message;
        controls.disabled = false;
        refreshFiles?.();
      } else {
        status.textContent = error.message + ' Введённые ответы пока остаются на экране. Перед обновлением формы перепишите их.';
        if (!form.querySelector('.activity-reload-btn')) {
          const reload = element('button', 'ghost activity-reload-btn', 'Обновить форму');
          reload.type = 'button';
          reload.onclick = renderReader;
          form.append(reload);
        }
      }
    } finally {
      activityRequests -= 1; reading.pendingTransfer=false;
      submittingWork=false;if(isQuiz) syncQuestionAIButtons();
      drainProgress();
      queueUpdateSync();
    }
  });
  return form;
}

function renderLibrary(data) {
  const parent = $('resource-content');
  const filters = element('form', 'webinar-month');
  const input = element('input', 'library-search');
  input.type = 'search';
  input.value = libraryQuery;
  input.placeholder = 'Название вебинара';
  input.setAttribute('aria-label', 'Поиск по записям вебинаров');
  input.maxLength = 150;
  const button = element('button', 'ghost', 'Найти');
  filters.append(input, button, internalLink('Календарь вебинаров', () => showResource('webinars')));
  filters.onsubmit = event => {
    event.preventDefault();
    libraryQuery = input.value.trim();
    libraryPage = 0;
    showResource('library');
  };
  parent.append(filters);
  const cards = element('div', 'course-grid');
  for (const item of data.items) {
    const card = element('article', 'course-card library-card');
    if (item.image) {
      const img = element('img');
      img.src = item.image;
      img.alt = '';
      img.loading = 'lazy';
      card.append(img);
    }
    card.append(internalLink(item.title, () => openReader('recording', item.title, item.url)));
    card.append(element('small', '', [item.author, item.date].filter(Boolean).join(' · ')));
    cards.append(card);
  }
  if (!data.items.length) empty(cards, 'По этому запросу записей нет.');
  parent.append(cards);
  const paging = element('div', 'webinar-month');
  if (libraryPage) paging.append(internalLink('← Предыдущая страница', () => {
    --libraryPage;
    showResource('library');
  }));
  if (data.more) paging.append(internalLink('Следующая страница →', () => {
    ++libraryPage;
    showResource('library');
  }));
  parent.append(paging);
}

function appendPdf(target, result, index, turnPage) {
  const toolbar = element('div', 'pdf-toolbar');
  for (const [label, delta] of [['← Предыдущая', -1], ['Следующая →', 1]]) {
    const button = element('button', 'ghost', label);
    button.disabled = index + delta < 0 || index + delta >= result.total;
    button.onclick = () => turnPage(index + delta);
    toolbar.append(button);
  }
  toolbar.append(element('span', 'muted', (index + 1) + ' / ' + result.total));
  const image = element('img', 'pdf-page');
  image.alt = 'Страница ' + (index + 1);
  image.src = result.image;
  target.append(toolbar, image);
}

function renderPdf(result, reading) {
  appendPdf($('reader-content'), result, reading.pdfIndex, index => {
    reading.pdfIndex = index;
    reading.scroll = 0;
    renderReader();
  });
}

function renderWebinars(data) {
  const parent = $('resource-content');
  const bar = element('div', 'webinar-month');
  bar.append(element('h2', '', data.month));
  bar.append(internalLink('Записи вебинаров', () => showResource('library')));
  for (const item of data.controls) {
    bar.append(internalLink(item.title, () => showResource('webinars', '', item.url)));
  }
  parent.append(bar);
  const list = element('div', 'panel list');
  parent.append(list);
  const items = data.events.map(event => {
    const day = event.date ? new Date(event.date * 1000).toLocaleDateString('ru-RU', {day: 'numeric', month: 'long', timeZone: 'Europe/Moscow'}) : '';
    return Object.assign({}, event, {when: [day, event.time].filter(Boolean).join(' · ')});
  });
  renderItems(list, items, 'event');
}

function contactList(contacts) {
  const list = element('ul', 'contact-list');
  for (const contact of contacts) {
    const row = element('li');
    if (contact.url) {
      const link = element('a', 'text-link', contact.label);
      link.href = contact.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      row.append(link);
    } else row.textContent = contact.label;
    list.append(row);
  }
  return list;
}

function renderCollegeContacts() {
  const parent = $('resource-content');
  const grid = element('div', 'college-contact-grid');
  for (const contact of COLLEGE_CONTACTS) {
    const card = element('article', 'panel resource-block');
    card.append(element('h2', '', contact.title), contactList(contact.lines));
    grid.append(card);
  }
  const sources = element('article', 'panel resource-block');
  sources.append(element('h2', '', 'Официальные источники'),
    element('p', 'muted', 'Контакты сверены 3 декабря 2026 года. Актуальные сведения и графики отделов — на сайтах колледжа.'),
    contactList(COLLEGE_CONTACT_SOURCES));
  parent.append(grid, sources);
}

function renderProfile(data) {
  const panel = element('article', 'panel resource-block');
  const header = element('div', 'profile-heading');
  if (data.identity.avatar) {
    const photo = element('img', 'profile-photo');
    photo.src = data.identity.avatar;
    photo.alt = '';
    header.append(photo);
  }
  header.append(element('h2', '', data.identity.name || model.profile.name));
  panel.append(header);
  const list = element('dl', 'profile-fields');
  for (const field of data.fields) {
    list.append(element('dt', '', field.label), element('dd', '', field.value));
  }
  panel.append(list);
  if (data.programs.length) {
    const programs = element('ul');
    for (const program of data.programs) programs.append(element('li', '', program.label));
    panel.append(element('h3', '', 'Учебные программы'), programs);
  }
  const author = element('section', 'author-contacts');
  author.append(element('h3', '', 'Связаться с автором приложения:'), contactList(AUTHOR_CONTACTS));
  panel.append(author);
  $('resource-content').append(panel);
}
function renderItems(parent, items, kind, follow = (url, title) => openMaterial(url, title)) {
  parent.replaceChildren();
  if (!items.length) { empty(parent, 'Пока ничего нет.'); return; }
  for (const item of items) {
    if (item.kind === 'раздел') {
      parent.append(element('h3', 'topic-section-title', item.title));
      continue;
    }
    if (kind === 'notification') {
      const details = element('details', 'notification-card');
      details.append(element('summary', '', item.title));
      details.append(element('p', 'notification-text', item.body || 'СДО не вернула текст уведомления.'));
      details.addEventListener('toggle', () => {
        if (details.dataset.restored) {delete details.dataset.restored;return;}
        if (!details.open) return;
        animateIn(details.querySelector('.notification-text'));
        logAction('notification', 'open');
        markNotification(item);
      });
      parent.append(details);
      continue;
    }
    const row = element('div', item.locked ? 'item item-locked' : 'item');
    row.append(kind === 'course' ? courseIcon(item) : element('div', 'item-icon', item.locked ? '🔒' : kind === 'event' ? '◷' : kind === 'deadline' ? '✓' : '✦'));
    const body = element('div', 'item-body');
    if (kind === 'event' && item.id) {
      body.append(internalLink(item.title, () => openReader('event', item.title, String(item.id))));
    } else if (item.url && kind !== 'event') {
      if (item.locked) body.append(element('strong','',item.title));
      else body.append(internalLink(item.title, () => follow(item.url, item.title, item)));
    } else {
      body.append(element('strong', '', item.title));
    }
    const detail = item.when ? String(item.when) : item.description || '';
    const lessonType = kind === 'event' ? calendarLessonLabel(item.title) : '';
    if (lessonType.startsWith('Демонстрационный экзамен')) body.append(element('small', 'event-lesson-type', lessonType));
    if (detail) body.append(element('small', '', detail));
    if (item.locked) {
      const conditions = item.conditions || [];
      const topics = item.required_topics || [];
      const simple = topics.length > 0 && conditions.length === topics.length &&
        conditions.every((condition, index) => condition.includes(topics[index]) &&
          /отмечен как выполненн|marked complete|marked as complete/i.test(condition));
      const reason = simple ? 'Нужно пройти: ' + topics.join('; ')
        : conditions.join('; ').replace(/^Недоступно[^:]*:\s*/i, '');
      body.append(element('small', 'locked-note', reason ? 'Недоступно. ' + reason : 'Недоступно'));
    }
    if (kind === 'course') {
      if ((item.state.tracked && !item.state.done) || item.locked) row.dataset.pending = '';
      if (!item.locked) addCourseState(body, item.state);
    } else if (item.completion) body.append(element('small', 'completion-note', item.completion));
    row.append(body);
    parent.append(row);
  }
}
function render(preserveNotificationList=false) {
  renderNotificationCount();
  renderMiniCalendar();
  showHomeLearning($('nav-program').value);
  if(!preserveNotificationList) renderItems($('notifications-list'), model.notifications, 'notification');
  paintCourseCatalog();
}

function closeNavigation(except = null) {
  for (const group of navGroups) {
    if (group !== except) group.open = false;
  }
}

function showProgramName() {
  const choice = $('nav-program').selectedOptions[0];
  $('home-program-name').textContent = choice?.textContent || '';
  $('home-program-name').classList.toggle('hidden', !choice);
}

function selectHomeProgram(id) {
  const selector = $('nav-program');
  if (id && selector.value !== id && [...selector.options].some(option => option.value === id)) {
    selector.value = id;
    showProgramName();
    loadHomePlan();
  }
}

async function renderHomePrograms() {
  const version = accountVersion;
  const selector = $('nav-program');
  const show = () => {
    $('nav-program-label').classList.remove('hidden');
    $('home-program-status').textContent = '';
    showProgramName();
  };
  if (!cachedPrograms.length) $('home-program-status').textContent = serverLoading;
  try {
    if (!programRequest && !await catalogSlot(version,true)) return false;
    const programs = await getPrograms();
    if (version !== accountVersion) return false;
    const previous = selector.value;
    const hadCached = cachedPrograms.length > 0;
    if (JSON.stringify(programs) !== JSON.stringify(cachedPrograms)) {
      paintPrograms(selector, programs);
    }
    cachedPrograms = programs;
    overallProgramsConfirmed = true; programsUnavailable = false;
    const ids = new Set(overallProgramIds());
    for (const id of planPresentation.keys()) if (!ids.has(id)) planPresentation.delete(id);
    if (overallSnapshot && !sameProgramScope(overallSnapshot.ids, overallProgramIds())) overallSnapshot = null;
    paintOverallProgress();
    queueProgress();
    show();
    scheduleHomeCache();
    if (!hadCached || selector.value !== previous) {
      showHomeLearning(selector.value);
    }
  } catch (error) {
    if (error instanceof DeferredStudyRead) {retryLearningWhenIdle(version);return false;}
    if (version === accountVersion) {
      if (!cachedPrograms.length) $('home-program-status').textContent = error.message;
      if (!overallProgramsConfirmed) {
        programsUnavailable = true; overallPhase = 'incomplete'; paintOverallProgress();
        showHomeLearning($('nav-program').value);
      }
    }
  }
}

const studentCardSeen = new Set();

function openStudentCardDialog(notice, automatic = false) {
  const key = `${accountVersion}:${notice.program}`;
  if (document.querySelector('.student-card-dialog[open], #release-notice[open], #update-dialog[open]') || forbidNewWork()) return;
  if (automatic && (studentCardSeen.has(key) || backgroundPaused() || $('page-home').classList.contains('hidden'))) return;
  studentCardSeen.add(key);
  const account = accountVersion;
  const dialog = element('dialog', 'student-card-dialog');
  const heading = element('h2', '', notice.title);
  heading.id = 'student-card-heading';
  heading.tabIndex = -1;
  dialog.setAttribute('aria-labelledby', heading.id);
  const error = element('p', 'student-card-error');
  error.setAttribute('role', 'alert');
  const actions = element('div', 'student-card-actions');
  const later = element('button', 'secondary', 'Позже');
  const sign = element('button', 'primary', 'Подписать');
  later.type = sign.type = 'button';
  later.addEventListener('click', () => dialog.close());
  let pending = false;
  dialog.addEventListener('cancel', event => { if (pending) event.preventDefault(); });
  dialog.addEventListener('close', () => dialog.remove(), {once: true});
  sign.addEventListener('click', async () => {
    if (pending) return;
    if (account !== accountVersion) { dialog.close(); return; }
    pending = true;
    sign.disabled = later.disabled = true;
    error.textContent = '';
    try {
      const result = await window.pywebview.api.sign_student_card(notice.program);
      if (!result.ok) throw Error(result.error);
      dialog.close();
      if (account !== accountVersion) return;
      homePlanCache.delete(notice.program);
      curriculumLoaded = '';
      await loadHomePlan();
      if (!$('page-curriculum').classList.contains('hidden')) await loadCurriculum(notice.program);
    } catch (failure) {
      error.textContent = failure.message || 'Не удалось подтвердить подпись в СДО.';
    } finally {
      pending = false;
      sign.disabled = later.disabled = false;
    }
  });
  actions.append(later, sign);
  dialog.append(heading, element('p', 'student-card-message', notice.message), error, actions);
  document.body.append(dialog);
  dialog.showModal();
  heading.focus({preventScroll: true});
  dialog.scrollTop = 0;
}

function studentCardBanner(notice) {
  const banner = element('article', 'student-card-notice');
  const button = element('button', 'primary', 'Открыть и подписать');
  button.type = 'button';
  button.addEventListener('click', () => openStudentCardDialog(notice));
  banner.append(element('strong', '', notice.title), button);
  return banner;
}

function startProgramButton(item) {
  const button = element('button', 'primary', 'Начать обучение');
  button.type = 'button';
  button.addEventListener('click', async () => {
    if (forbidNewWork()) return;
    const done = holdUpdate();
    button.disabled = true;
    try {
      const result = await window.pywebview.api.start_program(item.start_program);
      if (!result.ok) throw Error(result.error);
      homePlanCache.delete(item.start_program);
      curriculumLoaded = '';
      await loadHomePlan();
      if (!$('page-curriculum').classList.contains('hidden')) await loadCurriculum(item.start_program);
    } catch (error) {
      showMessage(error.message);
    } finally {
      button.disabled = false; done();
    }
  });
  return button;
}

// A saved row remembers an official, credential-free bookmark, not a new study-plan grant.
function safeSavedText(value,limit=250) {
  if (typeof value !== 'string' || value.length>limit || /(?:https?:\/\/|javascript:|data:|[\u0000-\u001f])/i.test(value)) return '';
  return value.trim();
}
function safePlanTime(t) { return Number.isSafeInteger(t) && t>0 && t<=Date.now(); }
function measurement(data,time) {
  const emptyTracker=data?.completed===0 && data.total===0;
  if (!safePlanTime(time) || (!emptyTracker && progressRatio(data)===null)) return null;
  return {completed:data.completed,total:data.total,time};
}
function safeBookmark(value,kind,id) {
  try {const u=new URL(value), keys=kind==='course'?['id','pid']:['id','pid','course'];
    return u.origin==='https://sdo.i-spo.ru' && !u.username && !u.password && !u.hash &&
      u.pathname===(kind==='course'?'/course/view.php':'/user/profile.php') && u.searchParams.get('id')===id &&
      [...u.searchParams].every(([k,v])=>keys.includes(k) && /^[1-9]\d{0,15}$/.test(v) && u.searchParams.getAll(k).length===1);
  } catch {return false;}
}
function presentationRow(row, fromDisk=false) {
  const title=safeSavedText(row?.title,500);
  if (!title || row.student_card || row.start_program) return null;
  const linkedId=(!fromDisk && row.accessible===true && !row.stale && courseKey(row.url).split('?id=')[1]) || '';
  const rawId=fromDisk ? row.courseId : linkedId && (!row.course_id || String(row.course_id)===linkedId) ? linkedId : '';
  const courseId=/^[1-9]\d{0,15}$/.test(String(rawId || '')) ? String(rawId) : '';
  const result={title, grade:safeSavedText(row.grade,128), status:Object.hasOwn(planStatus,row.status)?row.status:'unknown',
    semester:/^[1-9]\d?$/.test(String(row.semester || '')) ? String(row.semester) : '', courseId};
  const rememberedCourse=fromDisk ? row.courseUrl : row.url;
  if(courseId && safeBookmark(rememberedCourse,'course',courseId)) result.courseUrl=rememberedCourse;
  for (const [k,n] of [['teacher',160],['hours',64],['control',128]]) {
    const value=safeSavedText(String(row[k]??''),n); if(value) result[k]=value;
  }
  if(result.teacher && (!fromDisk || Object.hasOwn(row,'teacherId'))) {
    result.teacherId=fromDisk ? (/^[1-9]\d{0,15}$/.test(String(row.teacherId || ''))?String(row.teacherId):'')
      : teacherProfileId(row.teacher_url);
    const rememberedTeacher=fromDisk ? row.teacherUrl : row.teacher_url;
    if(result.teacherId && safeBookmark(rememberedTeacher,'teacher',result.teacherId)) result.teacherUrl=rememberedTeacher;
  }
  if (fromDisk) {
    const progress=measurement(row.progress,row.progress?.time);
    if(progress && courseId) result.progress=progress;
  }
  return result;
}
// A last-seen semester menu is display metadata. It must never enter a permission map.
function savedSemesterMenu(raw) {
  const safe=new Map(), states=['loaded','partial','unavailable','locked','empty'];
  if(!Array.isArray(raw?.semesters) || !raw.semesters.length || raw.semesters.length>99) return {};
  for(const entry of raw.semesters){
    if(typeof entry?.semester!=='string' || !/^[1-9]\d?$/.test(entry.semester) || !states.includes(entry.status) || safe.has(entry.semester)) return {};
    safe.set(entry.semester,{semester:entry.semester,status:entry.status});
  }
  return {semesters:[...safe.values()],selectedSemester:safe.has(raw.selectedSemester)?raw.selectedSemester:''};
}
function safeSemesterPeriod(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const iso = v => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v);
  if (!iso(raw.start) || !iso(raw.end)) return null;
  const toUtc = v => {
    const [y, m, d] = v.split('-').map(Number);
    const t = Date.UTC(y, m - 1, d);
    const dt = new Date(t);
    return (y >= 2000 && y <= 2100 && dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d) ? t : NaN;
  };
  const startUtc = toUtc(raw.start), endUtc = toUtc(raw.end);
  if (!Number.isFinite(startUtc) || !Number.isFinite(endUtc) || startUtc > endUtc) return null;
  const sem = typeof raw.semester === 'string' && /^[1-9]\d?$/.test(raw.semester) ? raw.semester : '';
  return {semester: sem, start: raw.start, end: raw.end};
}
function pluralDays(n) {
  const abs = Math.abs(n), m100 = abs % 100, m10 = abs % 10;
  if (m100 >= 11 && m100 <= 14) return 'дней';
  if (m10 === 1) return 'день';
  if (m10 >= 2 && m10 <= 4) return 'дня';
  return 'дней';
}
function formatShortDateRu(iso) {
  const [y, m, d] = iso.split('-');
  return `${d}.${m}.${y}`;
}
function renderHomeSemester(id, failure = false) {
  const box = $('home-semester'), badge = $('home-semester-badge');
  if (!box || !badge) return;
  const meta = id ? catalogMeta(id) : null;
  const period = safeSemesterPeriod(meta?.semesterPeriod);
  const semNum = period?.semester || meta?.selectedSemester || '';
  if (semNum) { badge.textContent = 'Семестр ' + semNum; badge.classList.remove('hidden'); }
  else { badge.textContent = ''; badge.classList.add('hidden'); }
  box.replaceChildren();
  if (period) {
    const toUtc = v => { const [y, m, d] = v.split('-').map(Number); return Date.UTC(y, m - 1, d); };
    const now = new Date();
    const todayUtc = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
    const startUtc = toUtc(period.start), endUtc = toUtc(period.end);
    const dayMs = 86_400_000;
    const totalDays = Math.max(1, Math.round((endUtc - startUtc) / dayMs) + 1);
    let pct, leftText, rightText;
    if (todayUtc < startUtc) {
      const until = Math.round((startUtc - todayUtc) / dayMs);
      pct = 0;
      leftText = `Начнётся через ${until} ${pluralDays(until)}`;
      rightText = `Всего ${totalDays} дн.`;
    } else if (todayUtc > endUtc) {
      pct = 100;
      leftText = 'Семестр завершён';
      rightText = `${totalDays} из ${totalDays} дн.`;
    } else {
      const elapsed = Math.min(totalDays, Math.round((todayUtc - startUtc) / dayMs) + 1);
      const remaining = Math.max(0, totalDays - elapsed);
      pct = Math.min(100, Math.max(0, Math.round((elapsed / totalDays) * 100)));
      leftText = remaining === 0 ? 'Последний день'
        : `${(remaining % 10 === 1 && remaining % 100 !== 11) ? 'Остался' : 'Осталось'} ${remaining} ${pluralDays(remaining)}`;
      rightText = `${elapsed} из ${totalDays} дн.`;
    }
    const dates = element('div', 'semester-dates', `${formatShortDateRu(period.start)} – ${formatShortDateRu(period.end)}`);
    const meterWrap = element('div', 'semester-meter-wrap');
    const meterHead = element('div', 'semester-meter-head');
    meterHead.append(element('span', '', 'Прошло времени'), element('strong', '', `${pct}%`));
    const bar = element('div', 'progress-total semester-progress-bar');
    bar.setAttribute('role', 'progressbar');
    bar.setAttribute('aria-label', 'Прошло времени семестра');
    bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuemax', '100');
    bar.setAttribute('aria-valuenow', String(pct));
    const fill = element('span');
    fill.style.width = pct + '%';
    bar.append(fill);
    meterWrap.append(meterHead, bar);
    const foot = element('div', 'semester-foot');
    foot.append(element('span', 'semester-remaining', leftText), element('span', 'semester-days', rightText));
    box.append(dates, meterWrap, foot);
    return;
  }
  const {rows} = id ? displayPlan(id) : {rows: null};
  const failed = failure || programsUnavailable || (id && planFailures.has(id));
  if ((!id && !cachedPrograms.length) || !Array.isArray(rows)) {
    empty(box, failed ? 'Не удалось загрузить сроки семестра.' : serverLoading);
    return;
  }
  empty(box, 'Даты текущего семестра в СДО не указаны.');
}
function catalogMeta(id) {
  const saved=savedSemesterMenu(planPresentation.get(id)),live=planMeta.get(id);
  const savedPeriod=safeSemesterPeriod(planPresentation.get(id)?.semesterPeriod);
  if(!live || live.stale) return {...saved,...(savedPeriod?{semesterPeriod:savedPeriod}:{})};
  if(live.complete) return live;
  const states=new Map((saved.semesters || []).map(x=>[x.semester,x]));
  for(const x of live.semesters || []) states.set(x.semester,x);
  const period=safeSemesterPeriod(live.semesterPeriod) || savedPeriod;
  return {...live,semesters:[...states.values()],selectedSemester:live.selectedSemester || saved.selectedSemester,
    ...(period?{semesterPeriod:period}:{})};
}
function restorePlanPresentation(raw) {
  planPresentation.clear();
  if (raw?.schema!==1 || !Array.isArray(raw.plans)) return;
  const ids=new Set(overallProgramIds());
  for(const plan of raw.plans) {
    if (!plan || !ids.has(plan.program) || !safePlanTime(plan.time) || typeof plan.complete!=='boolean' ||
        !Array.isArray(plan.rows) || plan.rows.length>10000 || planPresentation.has(plan.program)) continue;
    const rows=plan.rows.map(r=>presentationRow(r,true));
    if (rows.some(r=>!r) || (!rows.length && !plan.complete)) continue;
    const semesterPeriod=safeSemesterPeriod(plan.semesterPeriod);
    planPresentation.set(plan.program,{program:plan.program,time:plan.time,complete:plan.complete,rows,...savedSemesterMenu(plan),...(semesterPeriod?{semesterPeriod}:{})});
  }
  syncCurriculumTeachers();
}
function rememberLivePlan(id) {
  const meta=planMeta.get(id), live=homePlanCache.get(id);
  if (!meta || meta.stale || !Array.isArray(live)) return;
  const previous=planPresentation.get(id);
  const known=new Map((previous?.rows || []).filter(r=>r.courseId && r.progress).map(r=>[JSON.stringify([r.semester,r.courseId,r.status]),r.progress]));
  const rows=[];
  for(const item of disciplineRows(live)) {
    if(item.stale) continue;
    const row=presentationRow(item); if(!row) continue;
    const key=courseKey(item.url);
    // Warm a numerical measurement only after this session confirmed the exact course/program/semester.
    // Never reconstruct a course URL from stored IDs, nor convert a copied course name into a live link.
    const old=known.get(JSON.stringify([row.semester,row.courseId,row.status]));
    if (old && key && canOpenPlanItem(item) && !progressCache.has(key)) {
      progressCache.set(key,{time:old.time,data:{completed:old.completed,total:old.total}});
    }
    const current=key ? progressCache.get(key) : null, sampled=measurement(current?.data,current?.time);
    if(sampled) row.progress=sampled;
    else if (!current && old) row.progress=old;
    rows.push(row);
  }
  // An incomplete read must not erase a better saved plan. A confirmed, now-empty plan may replace it.
  if (!meta.complete && (!rows.length || previous && (previous.complete || previous.rows.length>rows.length))) return;
  const semesterPeriod=safeSemesterPeriod(meta.semesterPeriod);
  planPresentation.set(id,{program:id,time:planTimes.get(id),complete:!!meta.complete,rows,...savedSemesterMenu(meta),...(semesterPeriod?{semesterPeriod}:{})});
}
function storeCourseMeasurement(key,data,time) {
  const num=key.split('?id=')[1]; if(!num) return;
  const value=measurement(data,time);
  for(const [id,plan] of planPresentation) {
    const items=(homePlanCache.get(id) || []).filter(i=>!i.stale && canOpenPlanItem(i) && courseKey(i.url)===key);
    for(const row of plan.rows) {
      if(row.courseId!==num || !items.some(i=>row.status===i.status && row.semester===String(i.semester||''))) continue;
      if(value) row.progress={...value};
      else if(data?.total===0 && data.completed===0) delete row.progress;
    }
  }
}
function displayPlan(id) {
  const live=homePlanCache.get(id), meta=planMeta.get(id), saved=planPresentation.get(id);
  if(!saved) return {rows:live,used:false};
  const asSaved=r=>({title:r.title,grade:r.grade,status:r.status,semester:r.semester,course_id:r.courseId,
    program:id,teacher:r.teacher,teacherId:r.teacherId,hours:r.hours,control:r.control,savedOnly:true,savedVersion:accountVersion,savedMeasurement:r.progress});
  if(!live || planFailures.has(id) || meta?.stale) return {rows:saved.rows.map(asSaved),used:true,time:saved.time};
  if(meta?.complete) return {rows:live,used:false};
  // Keep history only where the server did not confirm the semester. Confirmed removals/locks win immediately.
  const real=live.filter(r=>!r.stale);
  const outcomes=new Map((meta?.semesters || []).map(s=>[String(s.semester),s.status]));
  const missing=saved.rows.filter(old=>!['loaded','locked','empty'].includes(outcomes.get(old.semester)) &&
    !real.some(r=>String(r.semester||'')===old.semester && (r.title===old.title ||
      old.courseId && String(r.course_id||courseKey(r.url).split('?id=')[1]||'')===old.courseId)));
  return {rows:[...real,...missing.map(asSaved)],used:missing.length>0,time:saved.time};
}
function showHomeLearning(id, failure=false) {
  renderHomeSemester(id, failure);
  const {rows,used,time}=displayPlan(id), plan=$('home-plan'), note=$('home-plan-cache-state');
  const failed=failure || programsUnavailable || planFailures.has(id);
  note.textContent=used && failed ? 'Не удалось обновить.' : '';
  note.title=note.textContent && time ? 'Последние данные: '+new Date(time).toLocaleString('ru-RU') : '';
  note.classList.toggle('hidden',!note.textContent);
  if (Array.isArray(rows)) paintHomePlan(plan,rows);
  else {
    renderProgress(); empty(plan,failed ? 'Не удалось обновить учебный план.' : serverLoading);
    if (failed) empty($('home-progress'),'Учебный план недоступен.');
  }
}
function paintHomePlan(plan, items) {
  renderProgress(items);
  plan.replaceChildren();
  const notices=items.filter(item=>item?.student_card || item?.start_program);
  const current=eligibleProgressRows(items);
  for (const item of orderedPlan([...notices,...current])) {
    if (item.student_card) { plan.append(studentCardBanner(item.student_card)); continue; }
    if (item.start_program) { plan.append(startProgramButton(item)); continue; }
    const row = element('div', 'home-plan-row');
    row.append(planTitle(item));
    const details = [semesterLabel(item), item.grade || statusLabel(item), item.hours, item.control].filter(Boolean);
    if (item.teacher || details.length) {
      const line = element('small');
      if (item.teacher) line.append(curriculumTeacher(item));
      if (details.length) line.append((item.teacher ? ' · ' : '') + details.join(' · '));
      row.append(line);
    }
    plan.append(row);
  }
  if (!plan.childElementCount) empty(plan,'Нет актуальных дисциплин. История доступна во вкладке «Курсы».');
}

const planRequests = new Map(), planTimes = new Map(), planFailures = new Map(), verifiedClicks = new Map();
const courseFailures = new Map(), dirtyProgress = new Set();

function courseKey(url) {
  try {
    const u = new URL(url), id = u.searchParams.get('id');
    if (!u.username && !u.password && u.origin === 'https://sdo.i-spo.ru' && u.pathname === '/course/view.php' && /^\d+$/.test(id || ''))
      return u.origin + u.pathname + '?id=' + id;
  } catch {}
  return '';
}

const planStatus = Object.freeze({active:'В процессе изучения', completed:'Сдано',
  debt:'Задолженность', overdue:'Срок истёк', unknown:'Статус не подтверждён'});
function statusLabel(item) { return planStatus[item.status] || planStatus.unknown; }
function relevantCourse(item) { return ['active','debt','overdue'].includes(item?.status); }
function semesterLabel(item) { return item.semester ? 'Семестр ' + item.semester : ''; }
function planTitle(item) {
  if(item.savedOnly && canCheckSavedTarget(item,'course')) return savedTargetLink(item,'course');
  return canOpenPlanItem(item) ? internalLink(item.title, () => openCurriculumCourse(item))
    : element('strong', '', item.title);
}
function restrictedSemester(item) {
  return (planMeta.get(String(item?.program))?.semesters || []).some(semester =>
    String(semester.semester) === String(item.semester) && ['locked','unavailable','empty'].includes(semester.status));
}
function canCheckSavedTarget(item,kind) {
  if(!homeCacheOwner || !item.savedOnly || item.savedVersion!==accountVersion || !item.program || !item.semester ||
     !planPresentation.has(String(item.program))) return false;
  const knownCourse=/^[1-9]\d{0,15}$/.test(item.course_id || '');
  if(kind==='course') return knownCourse && relevantCourse(item);
  // 1.73 didn't store teacher IDs. A named teacher on an authorized active row may ask the site
  // for the exact corresponding profile; a newer snapshot's explicitly absent profile stays plain text.
  return Boolean(item.teacher && (window.pywebview?.api?.open_saved_link ? item.teacherId : item.teacherId || item.teacherId===undefined && knownCourse && relevantCourse(item)));
}
function savedTargetLink(item,kind) {
  const name=kind==='course'?item.title:item.teacher;
  const link=internalLink(name,()=>openSavedTarget(item,kind,link));
  link.dataset.savedTarget=kind;
  return link;
}
function applyVerifiedSemesterScope(id, sem, scope) {
  const partial = scope?.semester?.status === 'partial';
  if (!scope || String(scope.semester?.semester) !== sem ||
      !(partial || ['loaded', 'locked', 'empty'].includes(scope.semester.status)) ||
      (partial && (scope.index !== 0 || scope.items?.length !== 1)) ||
      !Array.isArray(scope.items) ||
      scope.items.some(r => r.stale || String(r.program) !== id || String(r.semester) !== sem)) {
    throw Error('Не удалось подтвердить данные этого семестра.');
  }
  const previous = homePlanCache.get(id) || [], meta = planMeta.get(id);
  const complete = !partial && meta?.complete === true && !meta.stale;
  verifiedClicks.set(id, (verifiedClicks.get(id) || 0) + 1);
  // Refresh only the semester the portal actually returned. Other semesters, program
  // completeness and the time of the last full plan refresh are not inferred from a click.
  const priorTime = planTimes.get(id), saved = planPresentation.get(id);
  const semesterPeriod = safeSemesterPeriod(scope.semesterPeriod) ||
    safeSemesterPeriod(meta?.semesterPeriod) || safeSemesterPeriod(saved?.semesterPeriod);
  const rows = applyProgramPlan(id, {
    ok: true, complete, selectedSemester: scope.selectedSemester,
    semesters: [...(meta?.semesters || []).filter(r => String(r.semester) !== sem), scope.semester],
    items: [...previous.filter(r => String(r.semester) !== sem), ...scope.items],
    diagnostics: meta?.diagnostics,
    ...(semesterPeriod ? {semesterPeriod} : {}),
  }, partial);
  if (priorTime && !partial) planTimes.set(id, priorTime); else planTimes.delete(id);
  if (saved && !partial) {
    // Persist actual removals in a verified semester, even if other semesters were not read now.
    // Carry numerical measurements only by the same immutable course + status, never a URL/grant.
    const old = saved.rows.filter(r => r.semester === sem);
    const refreshed = scope.items.map(r => presentationRow(r)).filter(Boolean);
    for (const row of refreshed) {
      const masses = old.filter(r => r.courseId && r.courseId === row.courseId && r.status === row.status);
      if (masses.length === 1 && masses[0].progress) row.progress = masses[0].progress;
    }
    const pastMenu = savedSemesterMenu(saved);
    const semesters = [...(pastMenu.semesters || []).filter(r => r.semester !== sem), scope.semester];
    planPresentation.set(id, {
      ...saved, time: Date.now(), rows: [...saved.rows.filter(r => r.semester !== sem), ...refreshed],
      ...savedSemesterMenu({semesters, selectedSemester: scope.selectedSemester || pastMenu.selectedSemester}),
      ...(semesterPeriod ? {semesterPeriod} : {}),
    });
    flushHomeCache();
  }
  return rows;
}
async function openSavedTarget(item,kind,control) {
  if(submittingWork || !control.isConnected || !canCheckSavedTarget(item,kind)) return;
  const source=control.closest('.page'), account=accountVersion, owner=homeCacheOwner;
  const id=String(item.program),sem=String(item.semester);
  const key=JSON.stringify([account,id,sem,item.title,item.course_id || '',kind,kind==='teacher' && item.teacher,kind==='teacher' && item.teacherId]);
  if(!source || source.classList.contains('hidden') || !['page-home','page-courses','page-curriculum'].includes(source.id)) return;
  const pending=pendingSavedTargets.get(key);
  // Change the visible page in the click turn. A remembered title is enough to render the
  // destination shell; it never grants access to course materials or a teacher's profile.
  const page=kind==='course'?'course':'reader';
  const release=holdStudyNavigation(page);
  let reading=null;
  if(kind==='course') {
    courseReturnPage=source.id.slice(5);displayedCourse=null;++topicVersion;
    showPage('course');$('course-heading').textContent=item.title;empty($('assignment-list'),'Загружаю темы…');
  } else {
    reading=startReaderEntry('teacher',item.teacher,'','',null);++readerVersion;showReaderShell(reading);
  }
  const token=savedClickSequence;
  const current=()=>account===accountVersion && owner===homeCacheOwner && token===savedClickSequence &&
    !$('page-'+page).classList.contains('hidden') && (!reading || readerHistory.at(-1)===reading);
  control.setAttribute('aria-busy','true');
  try {
    // Don't wait for a background plan or use old in-memory grants. This is a new,
    // foreground, account-bound read of the official study plan, with no course/profile URL from disk.
    const descriptor={kind,title:item.title,courseId:String(item.course_id || '')};
    if(kind==='teacher'){descriptor.teacher=item.teacher;if(item.teacherId) descriptor.teacherId=item.teacherId;}
    const api=window.pywebview.api;
    const request=pending?.request || (api.open_saved_link ? api.open_saved_link(owner,id,sem,descriptor) : api.saved_plan_target(owner,id,sem,descriptor));
    pendingSavedTargets.set(key,{request,token});
    const result=await request;
    if(!current()) return;
    if(result?.denied===true) {
      // A confirmed removal in the live plan invalidates only this exact local bookmark.
      // A failed network read does not remove a previously known link.
      const saved=planPresentation.get(id);
      if(saved) {
        for(const row of saved.rows) if(row.semester===sem && row.title===item.title &&
          (kind==='course'?row.courseId===String(item.course_id):row.teacherId===item.teacherId)) {
          if(kind==='course'){row.courseId='';delete row.courseUrl;}
          else {row.teacherId='';delete row.teacherUrl;}
        }
        saved.time=Date.now();flushHomeCache();paintCourseCatalog();showHomeLearning($('nav-program').value);
      }
    }
    if(!result?.ok) throw Error(result?.error || 'Не удалось открыть страницу.');
    const scope=result.data;
    if(scope?.direct===true) {
      const target=scope.items?.[scope.index];
      if(!target || target.program!==id || String(target.semester)!==sem || target.title!==item.title) throw Error();
      if(kind==='course') {
        if(!scope.topics || target.course_id!==String(item.course_id) || !safeBookmark(target.url,'course',target.course_id)) throw Error();
        await selectCourse({...target,bookmarkView:true},true,scope.topics,true);
      } else {
        if(!scope.reader || target.teacher!==item.teacher || teacherProfileId(target.teacher_url)!==item.teacherId) throw Error();
        reading.url=reading.originalUrl=target.teacher_url;reading.avatar=target.teacher_avatar || '';
        paintReader(scope.reader,reading);revealContent($('reader-content'));
      }
      return;
    }
    const partial=scope?.semester?.status==='partial';
    if(partial && !(kind==='course'?scope.topics:scope.reader))
      throw Error('Не удалось подтвердить данные этого семестра.');
    const rows=applyVerifiedSemesterScope(id,sem,scope);
    const live=Number.isInteger(scope.index) && scope.index>=0 && scope.items[scope.index];
    const verified=live && rows.find(r=>r===live || r.program===live.program && r.semester===live.semester &&
      r.title===live.title && r.url===live.url && r.teacher_url===live.teacher_url);
    if(!verified || verified.title!==item.title || item.course_id && String(verified.course_id)!==String(item.course_id))
      throw Error('В текущем учебном плане нет подтверждённой ссылки.');
    if(kind==='course') {
      if(!scope.topics || !relevantCourse(verified) || !canOpenPlanItem(verified)) throw Error('СДО больше не разрешает открыть этот предмет.');
      await selectCourse(verified,true,scope.topics);
    } else {
      const confirmed=teacherProfileId(live.teacher_url);
      if(!scope.reader || !confirmed || live.teacher!==item.teacher || item.teacherId && confirmed!==item.teacherId)
        throw Error('СДО не подтвердила профиль этого преподавателя.');
      reading.url=reading.originalUrl=live.teacher_url;reading.avatar=live.teacher_avatar || '';
      const draft=[...pausedDrafts].find(([r])=>r.section==='teacher' && r.url===live.teacher_url);
      if(draft) paintReaderSnapshot(draft[1]);else {paintReader(scope.reader,reading);revealContent($('reader-content'));}
    }
  } catch {
    // A denied, failed, or stale response cannot reveal previous content or redirect the user.
    if(current()) {
      if(kind==='teacher') $('reader-status').textContent='Не удалось открыть профиль преподавателя.';
      else empty($('assignment-list'),'Не удалось открыть предмет.');
    }
  } finally {
    if(pendingSavedTargets.get(key)?.token===token) pendingSavedTargets.delete(key);
    control.removeAttribute('aria-busy');release();
  }
}
function canOpenPlanItem(item) {
  // Strictly the current student's plan row. Never derive links from an enrolment, title or course ID.
  return Boolean(item) && !item.savedOnly && item.stale!==true && !planMeta.get(String(item.program))?.stale && !restrictedSemester(item) && item.accessible === true && Boolean(courseKey(item.url))
      && !planFailures.has(String(item.program)) && (homePlanCache.get(String(item.program)) || []).includes(item);
}
function orderedPlan(items) {
  const rank = item => item.student_card || item.start_program ? 0 : relevantCourse(item) ? 1 :
    item.status === 'completed' ? 3 : 2;
  return [...items].sort((a,b) => rank(a) - rank(b));
}
function disciplineRows(items) {
  // Semester is part of the identity: the same title or Moodle ID may recur with a different result.
  const seen = new Set();
  return (items || []).filter(item => {
    if (!item || item.student_card || item.start_program || !item.title || (!item.savedOnly && restrictedSemester(item))) return false;
    const id = item.course_id || courseKey(item.url);
    // Without a confirmed ID keep each plan row. Equal names are not evidence of the same discipline.
    if (!id) return true;
    const key = JSON.stringify([item.program, item.semester, id, item.status]);
    if (seen.has(key)) return false;
    seen.add(key); return true;
  });
}
function courseGroups(parent, program, rows) {
  const groups = new Map();
  for (const item of rows) {
    const name = semesterLabel(item) || 'Семестр не указан';
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(item);
  }
  for (const [name, group] of groups) {
    const section = element('section', 'plan-course-group');
    const heading = element('h2','', (cachedPrograms.length > 1 ? program.label + ' · ' : '') + name);
    const grid = element('div', 'course-grid');
    for (const item of group) {
      const live=canOpenPlanItem(item);
      const lastState=catalogMeta(String(item.program))?.semesters?.find(x=>x.semester===String(item.semester))?.status;
      const saved=!live && canCheckSavedTarget(item,'course') && !['locked','empty'].includes(lastState);
      const open=live || saved;
      const card = element(open ? 'button' : 'article', open ? 'course-card' : 'course-card plan-course-closed');
      if (item.status === 'completed') card.classList.add('course-card-completed');
      const grade = item.grade || statusLabel(item);
      const detail = ['debt','overdue'].includes(item.status) && grade !== statusLabel(item) ? statusLabel(item) + ': ' + grade : grade;
      card.append(element('div',item.status === 'completed' ? 'course-mark course-mark-completed' : 'course-mark',open ? '▤' : item.status === 'completed' ? '✓' : '▤'), element('strong','',item.title),
        element('small','', [detail, open ? 'Смотреть темы →' : 'Переход в курс недоступен'].join(' · ')));
      if(open) {
        card.type='button';
        if(saved) card.dataset.savedTarget='course';
        card.addEventListener('click',()=>saved ? openSavedTarget(item,'course',card) : openCurriculumCourse(item));
      }
      grid.append(card);
    }
    section.append(heading,grid); parent.append(section);
  }
}
// Copy only this compact, structural report. Never stringify the bridge response or page HTML.
function safePlanDiagnostics(raw) {
  if (!['osek-plan-1','osek-plan-2'].includes(raw?.format) || !Number.isSafeInteger(raw.visibleCards) || raw.visibleCards < 0 ||
      !Array.isArray(raw.semesters) || !Array.isArray(raw.selectionSignals)) return null;
  const sem = n => typeof n === 'string' && /^[1-9]\d?$/.test(n);
  const known = (v,values) => typeof v === 'string' && values.includes(v);
  if (!(raw.selectedSemester === '' || sem(raw.selectedSemester))) return null;
  const result={format:raw.format,selectedSemester:raw.selectedSemester,visibleCards:raw.visibleCards,
    selectionSignals:raw.selectionSignals.filter(v => known(v,['native','current','label','tab','heading','url'])).slice(0,6),
    semesters:[]};
  if (Array.isArray(raw.controlKinds)) {
    const allowed=['selectedLabel','nativeSelect','numericOption','changeHandler','form','customSelector','customHandler','planLink','otherTarget','tab'];
    result.controlKinds=allowed.filter(value=>raw.controlKinds.includes(value));
  }
  for (const entry of raw.semesters.slice(0,99)) {
    if (!sem(entry?.semester) || !known(entry.state,['loaded','locked','empty','partial','unavailable']) ||
      !known(entry.source,['page','get','panel','none']) ||
      !known(entry.reason,['confirmed','no_read_link','response_mismatch','read_failed','unsupported_content','limit','account_unconfirmed','scope_mismatch','period_conflict','separate_intervals'])) return null;
    const row={semester:entry.semester,state:entry.state,source:entry.source,reason:entry.reason};
    if (raw.format==='osek-plan-2' && Array.isArray(entry.targets)) {
      const via=['option','control','getForm','form','change','click','literalRedirect','href','data-url','data-href'];
      const kinds=['absent','unclassified','placeholder','fragment','script','numericOption','outsideOrInvalid',
        'root','index','otherPath','disabled','nonGet','handler','dropdown','tab'];
      const hints=['sem','semester','semestr','semesterid','semester_id','semestr_id','term','id','sid','s',
        'semid','period','periodid','termid','viewuser','intervalid','otherKey','programAbsent','programMatches','programDiffers',
        'numericValues','mixedValues','nonNumericValues','repeatedKey','hasFragment','pathParameters','tooManyFields'];
      row.targets=entry.targets.slice(0,6).filter(t=>t && known(t.via,via) && known(t.kind,kinds))
        .map(t=>({via:t.via,kind:t.kind,hints:hints.filter(h=>Array.isArray(t.hints) && t.hints.includes(h))}));
    }
    result.semesters.push(row);
  }
  return result;
}
function setPlanOptions(select,choices) {
  const prior=select.value;
  if (JSON.stringify([...select.options].map(x=>[x.value,x.text]))===JSON.stringify(choices)) return;
  select.replaceChildren(...choices.map(([value,text])=>new Option(text,value)));
  if(choices.some(([key])=>key===prior)) select.value=prior;
}
function semesterChoices(scopes) {
  const known=new Set(), selected=new Set();
  for (const {meta,rows} of scopes) {
    if(meta?.selectedSemester && !meta.stale) selected.add(String(meta.selectedSemester));
    for(const row of [...(meta?.semesters || []),...(rows || [])]) {
      const sem=String(row.semester || '');if(/^[1-9]\d?$/.test(sem)) known.add(sem);
    }
  }
  return [['','Актуальные'],...[...known].sort((a,b)=>Number(a)-Number(b)).map(sem=>
    [sem,'Семестр '+sem+(selected.size===1 && selected.has(sem)?' · Действующий':'')])];
}
function paintCourseCatalog() {
  const list = $('courses-list'); list.replaceChildren();
  const select = $('course-semester'), programs = $('course-program');
  setPlanOptions(programs,[['','Все программы'], ...cachedPrograms.map(p=>[String(p.id),String(p.label || p.id)])]);
  $('course-program-label').classList.toggle('hidden', cachedPrograms.length<2);
  const scope = cachedPrograms.filter(p=>!programs.value || String(p.id)===programs.value);
  setPlanOptions(select,semesterChoices(scope.map(p=>({meta:catalogMeta(String(p.id)),rows:displayPlan(String(p.id)).rows}))));
  let total=0, notes=0, pending=false, failed=false;
  for(const program of scope) {
    const id=String(program.id), items=displayPlan(id).rows, meta=catalogMeta(id), sem=select.value;
    if(planFailures.has(id)) failed=true;
    if(!items) {pending=true;continue;}
    const period=sem && meta?.semesters?.find(x=>String(x.semester)===sem);
    if(period && (['locked','empty'].includes(period.status) || period.status==='unavailable' &&
         !items.some(r=>r.savedOnly && String(r.semester)===sem))) {
      const note=element('section','plan-course-note');
      const message=period.status==='locked' ? (period.message || 'Доступ закрыт.') :
        period.status==='empty' ? 'В этом семестре нет дисциплин.' : 'Не удалось загрузить этот семестр.';
      note.append(element('strong','',(scope.length>1 ? program.label+' · ' : '') + semesterLabel(period)),element('p','muted',message));
      list.append(note);notes++;continue;
    }
    const rows=sem ? disciplineRows(items).filter(item=>String(item.semester)===sem) : eligibleProgressRows(items);
    courseGroups(list,program,rows);total+=rows.length;
  }
  if(!total && !notes) empty(list, pending || !cachedPrograms.length ? 'Загружаю учебный план…' :
    failed ? 'Не удалось загрузить учебный план.' : select.value ? 'Нет подтверждённых дисциплин для выбранного семестра.' :
      'Нет текущих дисциплин или задолженностей по загруженным учебным планам.');

}
async function refreshCourseCatalog() {
  const account = accountVersion;
  paintCourseCatalog();
  try {
    if (await renderHomePrograms()===false) return;
    if (account !== accountVersion) return;
    if (!cachedPrograms.length) { empty($('courses-list'),'Не удалось загрузить учебные программы.'); return; }
    // Sequential, read-only fetches; simultaneous home/curriculum requests are coalesced by plan ID.
    for (const program of cachedPrograms) {
      if (account !== accountVersion || $('page-courses').classList.contains('hidden')) return;
      if (backgroundPaused()) {paintCourseCatalog();retryLearningWhenIdle(account);return;}
      try { await requestProgramPlan(String(program.id)); }
      catch (error) {if(error instanceof DeferredStudyRead) return;}
    }
    if (account === accountVersion) paintCourseCatalog();
  } catch { if (account === accountVersion) empty($('courses-list'),'Не удалось загрузить учебный план.'); }
}

function applyProgramPlan(id,result,preservePresentation=false) {
  if (!result.ok || !Array.isArray(result.items)) throw Error(result.error || 'Учебный план недоступен');
  const previous = homePlanCache.get(id);
  const meta = {complete:result.complete === true, stale:result.stale === true, diagnostics:safePlanDiagnostics(result.diagnostics), selectedSemester:String(result.selectedSemester || ''), semesters:Array.isArray(result.semesters) ? result.semesters : [], semesterPeriod:safeSemesterPeriod(result.semesterPeriod)};
  const changed = !previous || JSON.stringify(previous) !== JSON.stringify(result.items)
    || planFailures.has(id) || JSON.stringify(planMeta.get(id)) !== JSON.stringify(meta);
  if (changed) homePlanCache.set(id, result.items);
  planMeta.set(id, meta);
  planTimes.set(id, Date.now());
  planFailures.delete(id);
  if(!preservePresentation) rememberLivePlan(id);
  syncCurriculumTeachers();
  seedSavedOverall(); flushHomeCache();
  if (changed) {
    paintCourseCatalog();
    if ($('nav-program').value === id) showHomeLearning(id);
  }
  paintOverallProgress();
  return homePlanCache.get(id);
}

async function requestProgramPlan(id,progressDependency=false) {
  const account=accountVersion;
  if (homePlanCache.has(id) && Date.now()-(planTimes.get(id)||0)<progressFreshMs) return homePlanCache.get(id);
  if (planRequests.has(id)) return planRequests.get(id);
  // Don't register a queued idle request as running: a higher-priority caller may need that same
  // plan to authorize progress. Claim/deduplicate only once its network slot is granted.
  if (!await catalogSlot(account,progressDependency)) throw new DeferredStudyRead();
  return startProgramPlan(id);
}
function startProgramPlan(id) {
  const account = accountVersion, clickEpoch=verifiedClicks.get(id) || 0;
  if (homePlanCache.has(id) && Date.now() - (planTimes.get(id) || 0) < progressFreshMs)
    return Promise.resolve(homePlanCache.get(id));
  if (planRequests.has(id)) return planRequests.get(id);
  if (planFailures.has(id) && Date.now()-planFailures.get(id)<planFailureRetryMs)
    return Promise.reject(Error('Не удалось обновить учебный план.'));
  const request = Promise.resolve().then(() => {
    if(account!==accountVersion || backgroundPaused() || standardReads.size) throw new DeferredStudyRead();
    return window.pywebview.api.curriculum(id);
  }).then(result => {
    if (account !== accountVersion) throw Error('Учётная запись изменилась');
    if (result.deferred===true) throw new DeferredStudyRead();
    if ((verifiedClicks.get(id) || 0)!==clickEpoch) return homePlanCache.get(id) || [];
    return applyProgramPlan(id,result);
  }).catch(error => {
    if(account===accountVersion && (verifiedClicks.get(id) || 0)!==clickEpoch) return homePlanCache.get(id) || [];
    if (error instanceof DeferredStudyRead) {retryLearningWhenIdle(account);throw error;}
    if (account === accountVersion) {
      planFailures.set(id, Date.now()); planTimes.delete(id); planMeta.delete(id); homePlanCache.delete(id);
      paintCourseCatalog(); paintOverallProgress();
      if ($('nav-program').value === id) showHomeLearning(id,true);
    }
    throw error;
  }).finally(() => { if (planRequests.get(id) === request) planRequests.delete(id); });
  planRequests.set(id, request);
  return request;
}

async function loadHomePlan() {
  const version = ++planVersion, account = accountVersion;
  const program = $('nav-program').value;
  showHomeLearning(program);
  if (!program) return;
  try {
    const items = await requestProgramPlan(program);
    if (version !== planVersion || account !== accountVersion) return;
    showHomeLearning(program);
    const notice = items.find(item => item.student_card)?.student_card;
    if (notice) openStudentCardDialog(notice, true);
    queueProgress();
  } catch (error) {
    if (version !== planVersion || account !== accountVersion) return;
    if (!(error instanceof DeferredStudyRead)) showHomeLearning(program,true);
  }
}

const progressRows = new Map();
// Opening always revalidates the live course in the bridge; this backoff only applies to a failed plan read.
const progressFreshMs = 5 * 60_000, planFailureRetryMs = 90_000;
const progressReadTimeoutMs = 20_000;
class ProgressReadTimeout extends Error {}
// Bound a bridge read even if the native UI never answers. A late reply cannot mutate this cycle.
async function boundedProgressRead(promise) {
  let timer;
  try {
    return await Promise.race([promise,new Promise((_,reject) => {
      timer = setTimeout(()=>reject(new ProgressReadTimeout('СДО не ответила вовремя')),progressReadTimeoutMs);
    })]);
  } finally { clearTimeout(timer); }
}
function overallProgramIds() { return [...new Set(cachedPrograms.map(p => String(p.id)))].sort(); }
function sameProgramScope(a,b) { return a.length === b.length && a.every((id,i)=>id === b[i]); }
function restoreOverall(data, ids) {
  // Presentation only; never restores a plan row, a URL or an access decision.
  const count = v => Number.isSafeInteger(v) && v >= 0;
  if (!data || data.schema !== 2 || !Array.isArray(data.ids) || !ids.length ||
      !sameProgramScope(data.ids, ids) || !Number.isFinite(data.pct) || data.pct < 0 || data.pct > 100 ||
      !count(data.observed) || !count(data.expected) || !count(data.programs) || !data.programs ||
      (!count(data.eligiblePrograms) || data.eligiblePrograms > ids.length || data.programs > data.eligiblePrograms) || data.observed < data.programs || data.observed > data.expected ||
      typeof data.exact !== 'boolean' || (data.exact && (data.observed !== data.expected || data.programs !== data.eligiblePrograms)) ||
      !Number.isSafeInteger(data.time) || data.time <= 0 || data.time > Date.now()) return null;
  const {pct,observed,expected,programs,eligiblePrograms,exact,time} = data;
  return {schema:2,ids:[...ids],pct,observed,expected,programs,eligiblePrograms,exact,time};
}
let progressDwell, progressRefresh;

function progressRatio(data) {
  if (!data || !Number.isInteger(data.total) || !Number.isInteger(data.completed) ||
      data.total < 1 || data.completed < 0 || data.completed > data.total) return null;
  return data.completed / data.total;
}

function saveProgress(url, data) {
  const key = courseKey(url);
  if (!key) return;
  const time=Date.now(); progressCache.set(key,{data,time});
  storeCourseMeasurement(key,data,time);
  courseFailures.delete(key);
  scheduleHomeCache();
  const entry = progressRows.get(key);
  if (entry) paintProgress(entry, data);
  if (!progressLoading) queueProgress();
}

const progressGroupLabels = new Map([
  ['debt','Задолженности и просроченные дисциплины'],
  ['current','Остальные дисциплины'],
  ['done','Дисциплины с прогрессом 100%'],
]);
function placeProgressEntry(entry) {
  const panel = $('home-progress'), row = entry.row;
  // A full activity tracker does not supersede an academic debt in the plan.
  const key = entry.debt ? 'debt' : entry.done ? 'done' : 'current';
  const previous = row.parentElement;
  if (previous?.dataset.progressGroup === key) return;
  const keys = [...progressGroupLabels.keys()];
  let group = [...panel.children].find(node => node.dataset.progressGroup === key);
  if (!group) {
    group = element('div','progress-group'); group.dataset.progressGroup=key;
    group.setAttribute('role','group'); group.setAttribute('aria-label',progressGroupLabels.get(key));
    const after = [...panel.children].find(node => keys.indexOf(node.dataset.progressGroup)>keys.indexOf(key));
    panel.insertBefore(group,after || null);
  }
  // Current/debt groups follow plan order. A newly finished course goes last among completions.
  const next = key === 'done' ? null :
    [...group.children].find(node => +node.dataset.planOrder > +row.dataset.planOrder) || null;
  const focus = row.contains(document.activeElement) ? document.activeElement : null;
  if (row.isConnected && typeof group.moveBefore === 'function') group.moveBefore(row,next);
  else {
    group.insertBefore(row,next);
    if (focus?.isConnected && document.activeElement !== focus) focus.focus({preventScroll:true});
  }
  if (previous?.classList.contains('progress-group') && !previous.childElementCount) previous.remove();
}

// Same set for both home cards and their arithmetic mean. A debt outranks a duplicate active entry;
// completed courses from the current semester remain as 100% entries at the bottom and count toward the mean.
function currentSemesters(items) {
  const sems = new Set();
  for (const row of items || []) {
    if (!row || row.student_card || row.start_program) continue;
    const meta = planMeta.get(String(row.program));
    if (meta?.selectedSemester) sems.add(String(meta.selectedSemester));
    if (row.status === 'active' && row.semester) sems.add(String(row.semester));
  }
  return sems;
}
function isPassedCurrentCourse(item, activeSems) {
  if (item?.status !== 'completed' || !item?.semester) return false;
  return activeSems.has(String(item.semester));
}
function eligibleProgressRows(items) {
  const all=items || [];
  const activeSems=currentSemesters(all);
  const rows=[...disciplineRows(all.filter(r=>!r.savedOnly)),...all.filter(r=>r.savedOnly)]
    .filter(r=>relevantCourse(r) || isPassedCurrentCourse(r,activeSems));
  const key=r=>r.savedOnly ? r.course_id || '' : canOpenPlanItem(r) ? courseKey(r.url).split('?id=')[1] : '';
  const debts=new Set(rows.filter(r=>!['active','completed'].includes(r.status)).map(key).filter(Boolean)), seen=new Set();
  return rows.filter(r=>{
    const id=key(r); if(!id) return true;
    if(seen.has(id) || r.status==='active' && debts.has(id)) return false;
    seen.add(id);return true;
  });
}
function displayedPercent(data) {
  const ratio=progressRatio(data); return ratio===null ? null : ratio===1 ? 100 : Math.min(99,Math.round(ratio*100));
}
function overallResult(ids,means,exact,observed,expected,eligiblePrograms,time) {
  if(!means.length) return null;
  const mean=means.reduce((x,y)=>x+y,0)/means.length;
  return {schema:2,ids,pct:mean===100 ? 100 : Math.min(99.9,Math.round(10*mean)/10),
    exact,observed,expected,programs:means.length,eligiblePrograms,time};
}
// Reconstruct once, never with a rolling denominator. This also migrates an older per-course cache
// after this student's current rows have been established, without displaying the obsolete archive-inclusive total.
function seedSavedOverall() {
  const ids=overallProgramIds(); if(overallSnapshot || !ids.length) return;
  const means=[]; let expected=0,exact=true,time=Date.now();
  for(const id of ids) {
    const plan=planPresentation.get(id); if(!plan) return;
    const rows=eligibleProgressRows(plan.rows.map(r=>({...r,savedOnly:true,course_id:r.courseId})));
    if(!plan.complete || plan.rows.some(r=>r.status==='unknown')) exact=false;
    time=Math.min(time,plan.time);
    if(!rows.length) continue;
    const marks=[];
    for(const row of rows) {
      if(row.status==='completed') { marks.push(100); continue; }
      const percent=displayedPercent(row.progress); if(percent===null) return;
      marks.push(percent);time=Math.min(time,row.progress.time);
    }
    expected+=marks.length; means.push(marks.reduce((a,b)=>a+b,0)/marks.length);
  }
  if(means.length) {
    overallSnapshot=overallResult(ids,means,exact,expected,expected,means.length,time);
    paintOverallProgress();
  }
}
// Expiration schedules a refresh; it must never change the displayed denominator mid-cycle.
function collectOverall(ids, started) {
  const means = [];
  let exact = true, interrupted = false, observed = 0, expected = 0, eligiblePrograms = 0, time = Date.now();
  const fresh = value => Number.isFinite(value) && value <= Date.now() && value >= started - progressFreshMs;
  for (const id of ids) {
    const meta=planMeta.get(id), planTime=planTimes.get(id);
    if (!meta || meta.stale || planFailures.has(id) || !fresh(planTime)) {
      exact=false;interrupted=true;continue;
    }
    const rows=eligibleProgressRows(displayPlan(id).rows), known=[];
    if(rows.length) eligiblePrograms++;
    time=Math.min(time,planTime); expected+=rows.length;
    for(const item of rows) {
      if(item.status==='completed') { known.push(100);continue; }
      if(item.stale || item.savedOnly) { interrupted=true;continue; }
      if(!canOpenPlanItem(item)) continue;
      const key=courseKey(item.url), cached=progressCache.get(key);
      if(courseFailures.has(key) || dirtyProgress.has(key) || !fresh(cached?.time)) {
        interrupted=true;continue;
      }
      const percent=displayedPercent(cached.data);
      if(percent!==null) { known.push(percent);time=Math.min(time,cached.time); }
    }
    if(!meta.complete || known.length!==rows.length || disciplineRows(homePlanCache.get(id)).some(r=>r.status==='unknown')) exact=false;
    if(known.length) {
      means.push(known.reduce((sum,value)=>sum+value,0)/known.length); observed+=known.length;
    }
  }
  return {interrupted,noActive:exact && !expected,snapshot:overallResult(ids,means,exact,observed,expected,eligiblePrograms,time)};
}
let overallNoActive=false;
function commitOverall(ids, started) {
  const {snapshot,interrupted,noActive}=collectOverall(ids,started);
  const prior=overallSnapshot, priorPhase=overallPhase, priorEmpty=overallNoActive;
  overallNoActive=noActive;
  // A transport failure is not a curriculum change. Keep last published coverage rather than
  // substituting a mean whose denominator depends on which request happened to fail.
  if (!interrupted || !overallSnapshot) {
    if (JSON.stringify(overallSnapshot) !== JSON.stringify(snapshot)) {
      overallSnapshot = snapshot;
    }
  }
  overallPhase = interrupted ? 'incomplete' : 'settled';
  if(prior!==overallSnapshot || priorPhase!==overallPhase || priorEmpty!==overallNoActive) flushHomeCache();
  paintOverallProgress();
}
function paintOverallProgress() {
  const meter = $('home-progress-total'), fill = meter.firstElementChild;
  const label = $('home-progress-total-value'), explanation = $('home-progress-explanation');
  const snapshot = overallSnapshot, pct = snapshot?.pct ?? null;
  const old = snapshot && overallPhase !== 'settled';
  const previous = snapshot?.exact ? 'Последний расчёт' : 'Последний предварительный расчёт';
  const scope = overallPhase === 'refreshing' || overallPhase === 'initial' ?
    (snapshot ? previous + ' · обновляем данные…' : 'Собираем данные для расчёта…') :
    overallPhase === 'incomplete' ?
      (snapshot ? previous + ' · не все данные обновились' : 'СДО не вернула достаточно данных для расчёта.') :
    !snapshot ? (overallNoActive ? 'Нет актуальных дисциплин.' : 'Пока нет подтверждённых отметок для расчёта.') : !snapshot.exact ? 'По доступным данным' : '';
  const text = pct === null ? '' : pct.toLocaleString('ru-RU') + '%';
  const detail = !snapshot ? scope : [
    old ? 'Данные на ' + new Date(snapshot.time).toLocaleString('ru-RU') + '.' : '',
    snapshot.exact ? 'Среднее по актуальным дисциплинам всех программ, включая задолженности.' :
      'Предварительное среднее по актуальным дисциплинам всех программ. Неизвестные результаты не учтены.',
    'Дисциплин с результатом: ' + snapshot.observed + ' из ' + snapshot.expected +
      ' в известных планах; программ с данными: ' + snapshot.programs + ' из ' + snapshot.eligiblePrograms + ' с актуальными дисциплинами.'
  ].filter(Boolean).join(' ');
  if (label) { if (label.textContent !== text) label.textContent = text; label.title = detail; }
  explanation.textContent = scope;
  explanation.title = detail;
  explanation.classList.toggle('hidden',!scope);
  const width = (pct ?? 0) + '%';
  if (fill.style.width !== width) fill.style.width = width;
  meter.classList.remove('hidden');
  if (pct === null) meter.removeAttribute('aria-valuenow');
  else if (meter.getAttribute('aria-valuenow') !== String(pct)) meter.setAttribute('aria-valuenow',String(pct));
  meter.setAttribute('aria-label', old ? 'Общий прогресс по последнему расчёту' : snapshot?.exact ?
    'Средний прогресс по всем учебным программам' : snapshot ? 'Предварительный прогресс по доступным данным' :
    'Общий прогресс пока неизвестен');
  meter.title = [text,scope,detail].filter(Boolean).join('. ');
  meter.setAttribute('aria-valuetext',meter.title);
}

function paintProgress(entry, data) {
  const {row, status, bar} = entry;
  const {completed, total} = data;
  // No tracked topics or a malformed count is unknown, never a zero grade.
  entry.ratio = progressRatio(data);
  const done = entry.ratio === 1;
  const moved = row.isConnected && entry.done !== done;
  entry.done = done;
  if (moved) placeProgressEntry(entry);
  bar.classList.toggle('hidden', entry.ratio === null);
  if (entry.ratio === null) {
    status.textContent = total === 0 && completed === 0 ? 'Нет отметок СДО' : 'Нет данных';
    status.removeAttribute('title');
    return;
  }
  status.textContent = displayedPercent(data) + '%';
  status.title = `Выполнено тем с отметками СДО: ${completed} из ${total}`;
  bar.max = total;
  bar.value = completed;
}

function canPollProgress() {
  return homeCacheOwner && !backgroundPaused() &&
    !$('page-home').classList.contains('hidden');
}
function queueProgress() {
  if (canPollProgress()) drainProgress();
  else if(homeCacheOwner && !$('page-home').classList.contains('hidden')) progressPostponed=true;
}

const progressBatchLimit=1;
async function readCourseMarks(api,batch,parallel) {
  // Native code bounds concurrent authenticated GETs and validates each course against the live plan.
  // Never re-send a rejected batch through the legacy path; this fallback is for an older bridge only.
  if (!parallel) return [await api.course_progress(batch[0].url,batch[0].refresh)];
  const result=await api.course_progress_batch(batch.map(({url,refresh})=>({url,refresh})));
  if (result?.deferred===true) return batch.map(()=>({deferred:true,reason:result.reason,retryAfter:result.retryAfter}));
  // Do not align a truncated or malformed reply with the wrong student's course.
  if (result?.ok!==true || !Array.isArray(result.items) || result.items.length!==batch.length)
    throw Error('Не удалось получить результаты группы дисциплин.');
  return result.items;
}

async function drainProgress() {
  if (progressLoading || !canPollProgress() || !overallProgramsConfirmed || Date.now()<progressRateResumeAt) return;
  const ids = overallProgramIds();
  if (!ids.length) return;
  progressLoading = true;
  const run = ++progressRun, account = accountVersion, started = Date.now();
  const api=window.pywebview.api, parallel=typeof api.course_progress_batch==='function';
  const recent = t => Number.isFinite(t) && t <= Date.now() && t >= started - progressFreshMs;
  const beginRead = () => {
    if (overallPhase !== 'refreshing') { overallPhase = 'refreshing'; paintOverallProgress(); }
  };
  const visitedPlans = new Set(), visitedCourses = new Set();
  let failures = 0, consecutiveFailures = 0, stop = false, yielded = false;
  const failed = error => {
    failures++; consecutiveFailures++;
    stop = error instanceof ProgressReadTimeout || consecutiveFailures >= 2;
  };
  try {
    while (account === accountVersion && canPollProgress()) {
      // Stop an offline sweep instead of waiting a separate bridge timeout for every course.
      if (stop || failures && Date.now()-started >= 45_000) {
        if (sameProgramScope(ids,overallProgramIds())) commitOverall(ids,started);
        break;
      }
      const programs = ids;
      // Preserve curriculum order except retrying previously failing endpoints last. Preserve the source URL for Moodle even when canonical IDs coincide.
      const all = new Map();
      for (const id of programs) {
        if (!recent(planTimes.get(id))) continue;
        for (const item of disciplineRows(homePlanCache.get(id))) {
          const key = courseKey(item.url);
          if (item.stale !== true && !planMeta.get(id)?.stale && relevantCourse(item) && canOpenPlanItem(item) && !all.has(key)) all.set(key,item);
        }
      }
      const next = [...all].sort(([a],[b])=>Number(courseFailures.has(a))-Number(courseFailures.has(b)) ||
        Number(progressRows.has(b))-Number(progressRows.has(a))).filter(([key]) => {
        if (visitedCourses.has(key)) return false;
        const cached = progressCache.get(key);
        if (dirtyProgress.has(key)) return true;
        if (recent(courseFailures.get(key))) return false;
        if (!courseFailures.has(key) && recent(cached?.time)) return false;
        // A 100% activity tracker is still a measurement, not a plan-level passing grade.
        return true;
      }).slice(0,parallel ? progressBatchLimit : 1);
      if (!next.length) {
        const id = [...programs].sort((a,b)=>Number(planFailures.has(a))-Number(planFailures.has(b))).find(id => !visitedPlans.has(id) && !recent(planFailures.get(id)) &&
          (!homePlanCache.has(id) || !recent(planTimes.get(id))));
        if (!id) {
          if (sameProgramScope(ids,overallProgramIds())) commitOverall(ids,started);
          break;
        }
        beginRead(); visitedPlans.add(id);
        try {
          // The meter's deadline does not cancel a shared curriculum request used by the catalog.
          if(!await catalogSlot(account,true) || !canPollProgress()) break;
          await boundedProgressRead(startProgramPlan(id)); consecutiveFailures = 0;
        } catch (error) {
          if (account !== accountVersion) return;
          if (error instanceof DeferredStudyRead || error instanceof ProgressReadTimeout && backgroundPaused()) {
            retryLearningWhenIdle(account); break;
          }
          if (error instanceof ProgressReadTimeout) planFailures.set(id,Date.now());
          failed(error);
        }
        continue;
      }
      beginRead();
      const batch=next.map(([key,item])=>{
        visitedCourses.add(key);
        const visible=progressRows.get(key);if(visible) pendingProgress.delete(visible);
        return {key,item,url:item.url,cached:progressCache.get(key),refresh:dirtyProgress.delete(key)};
      });
      let replies=[],readError;
      try {
        replies=await boundedProgressRead(readCourseMarks(api,batch,parallel));
      } catch(error) {readError=error;}
      if(account!==accountVersion || run!==progressRun) return;
      for(const [index,{key,item,url,cached,refresh}] of batch.entries()) {
        // Ignore an obsolete measurement (opened course, subsequent submission or a changed live grant).
        if (progressCache.get(key)!==cached || dirtyProgress.has(key) || !canOpenPlanItem(item)) continue;
        const result=replies[index];
        if (result?.deferred===true || readError instanceof ProgressReadTimeout && backgroundPaused()) {
          // A worker cannot blend a stale plan/permission with a new mark. Reconfirm this program once
          // after yielding; do not clear displayed rows or run a whole-plan traversal in every worker.
          if(result?.reason==='plan_refresh') planTimes.delete(String(item.program));
          if(result?.reason==='rate_limit' && Number.isSafeInteger(result.retryAfter) && result.retryAfter>0)
            progressRateResumeAt=Math.max(progressRateResumeAt,Date.now()+result.retryAfter*1000);
          if(refresh) dirtyProgress.add(key);
          yielded=true;continue;
        }
        if (!readError && result?.ok===true && measurement(result.data,Date.now())) {
          saveProgress(url,result.data);consecutiveFailures=0;continue;
        }
        courseFailures.set(key,Date.now());failed(readError);
        const row=progressRows.get(key);
        if(row && !cached) row.status.textContent='Прогресс недоступен';
        if(row && cached) row.status.title='Не удалось обновить. Показан последний загруженный прогресс.';
      }
      if(yielded) {
        // The native foreground may outlive this JS turn. Never hot-retry a dirty course or publish an incomplete wave.
        const delays=[750,2000,5000], backoff=progressRateResumeAt-Date.now();
        if(backoff>0) retryLearningWhenIdle(account,Math.min(backoff,120_000));
        else if(progressDeferrals<delays.length) retryLearningWhenIdle(account,delays[progressDeferrals++]);
        break;
      }
      progressDeferrals=0;
    }
  } finally {
    if (run === progressRun) {
      progressLoading = false;notifyStudyLane();
      if (backgroundPaused()) progressPostponed=true;
      if ((!sameProgramScope(ids,overallProgramIds()) || [...visitedCourses].some(key=>dirtyProgress.has(key))) &&
          !yielded && !retryStudyTimer && canPollProgress()) queueMicrotask(queueProgress);
    }
  }
}

function progressVisible(row) {
  const panel = $('home-progress').getBoundingClientRect();
  const box = row.getBoundingClientRect();
  return box.bottom > panel.top && box.top < panel.bottom;
}

function checkCompletedAfterDwell() {
  clearTimeout(progressDwell);
  progressDwell = setTimeout(() => {
    for (const entry of progressRows.values()) {
      if (entry.done && progressVisible(entry.row)) pendingProgress.add(entry);
    }
    drainProgress();
  }, 850);
}
const progressPanel = $('home-progress');
progressPanel.addEventListener('scroll', checkCompletedAfterDwell, {passive:true});
progressPanel.addEventListener('pointerenter', checkCompletedAfterDwell);
progressPanel.addEventListener('focusin', checkCompletedAfterDwell);
progressPanel.addEventListener('pointerleave', () => clearTimeout(progressDwell));
document.addEventListener('visibilitychange', () => {notifyStudyLane();queueProgress();});

function renderProgress(planItems) {
  ++progressVersion;
  pendingProgress.clear();
  progressRows.clear();
  clearTimeout(progressDwell);
  const panel = $('home-progress');
  const oldFocus = document.activeElement?.closest('#home-progress .progress-course-name');
  const focusKey = oldFocus?.closest('.progress-row')?.dataset.focusKey;
  const scroll = panel.scrollTop;
  panel.replaceChildren();
  paintOverallProgress();
  if (!Array.isArray(planItems)) { empty(panel, 'Загружаю учебный план…'); return; }
  let shown = 0, restoreFocus = null;
  for (const course of eligibleProgressRows(planItems)) {
    const url = canOpenPlanItem(course) ? course.url : '', key = courseKey(url);
    const row = element('div', 'progress-row');
    row.dataset.planOrder = String(shown++);
    if (key) row.dataset.focusKey=JSON.stringify([course.program,course.semester,key]);
    const heading = element('div', 'progress-heading');
    const status = element('small', 'progress-value', 'Загружаю…');
    const bar = element('progress', 'study-progress');
    bar.setAttribute('aria-label', course.title + ' · выполнено тем с отметками СДО');
    bar.classList.add('hidden');
    // Exactly the same title component (and live permission check) as the neighbouring study plan.
    const name = planTitle(course);
    name.classList.add('progress-course-name');
    heading.append(name, status);
    row.append(heading, bar);
    if (course.status !== 'active') row.append(element('small','muted',
      [course.status === 'completed' ? (course.grade || statusLabel(course)) : statusLabel(course),semesterLabel(course)].filter(Boolean).join(' · ')));
    const completedCourse = course.status === 'completed';
    const entry = {url:completedCourse ? '' : url,row,status,bar,debt:!completedCourse && course.status !== 'active',dirty:false,done:completedCourse,ratio:completedCourse ? 1 : null};
    if (completedCourse) {
      paintProgress(entry,{completed:1,total:1});
      status.title = course.grade ? 'Зачтено · ' + course.grade : 'Зачтено';
      row.classList.add('progress-row-completed');
    } else if (course.savedOnly) {
      if (course.savedMeasurement) {
        paintProgress(entry,course.savedMeasurement);
        status.title+=' · сохранено '+new Date(course.savedMeasurement.time).toLocaleString('ru-RU');
      } else status.textContent='Нет данных';
    } else if (!url) status.textContent = 'Нет данных';
    else {
      progressRows.set(key,entry);
      const cached = progressCache.get(key);
      if (cached) paintProgress(entry,cached.data);
      if (focusKey && focusKey === row.dataset.focusKey) restoreFocus = name;
    }
    placeProgressEntry(entry);
  }
  if (!shown) { empty(panel, (planMeta.get($('nav-program').value) || planPresentation.get($('nav-program').value))?.complete
    ? 'Нет текущих дисциплин или задолженностей.' : 'Список текущих дисциплин пока не подтверждён.'); return; }
  paintOverallProgress();
  if (restoreFocus) { panel.scrollTop = scroll; restoreFocus.focus({preventScroll:true}); }
  queueProgress();
}

function dayKey(date) {
  return [date.getFullYear(), date.getMonth(), date.getDate()].join('/');
}

function eventDay(item) {
  if (!item.url) return '';
  const time = Number(new URL(item.url).searchParams.get('time'));
  return Number.isFinite(time) && time > 0 ? dayKey(new Date(time * 1000)) : '';
}

function calendarLessonLabel(name) {
  const labels = {лк: 'Лекция', пз: 'Практическое занятие', семинар: 'Семинар', дэ: 'Демонстрационный экзамен'};
  const suffix = name.match(/\s+\((лк|пз|семинар|дэ)\s*(\d*)\)\s*$/i)
    || name.match(/(?:^|\s[–—-]\s|\s+)(дэ)\s*(\d*)\s*$/i);
  if (!suffix) return '';
  const label = labels[suffix[1].toLowerCase()];
  return suffix[2] ? label + ' ' + suffix[2] : label;
}

function renderMiniEvents() {
  const events = selectedDayEvents ?? model.events.filter(item => eventDay(item) === dayKey(selectedDay));
  const list = $('mini-events');
  list.replaceChildren();
  if (!events.length) {
    empty(list, 'На этот день в СДО нет событий.');
    return;
  }
  for (const item of events) {
    const row = element('div', 'item');
    const body = element('div', 'item-body');
    const times = String(item.when || '').match(/\b(?:[01]?\d|2[0-3]):[0-5]\d\b/g);
    const time = times?.slice(0, 2).join(' – ') || item.when;
    if (time) body.append(element('small', 'event-time', time));

    const title = item.title;
    const label = calendarLessonLabel(title);
    if (item.id) body.append(internalLink(title, () => openReader('event', item.title, String(item.id))));
    else body.append(element('strong', '', title));
    if (label) body.append(element('small', 'event-lesson-type', label));
    row.append(body);
    list.append(row);
  }
}

function renderMiniCalendar() {
  const month = visibleMonth.getMonth();
  const year = visibleMonth.getFullYear();
  const slot = $('mini-days');
  const eventDays = new Set(model.events.map(eventDay));
  const selected = dayKey(selectedDay);
  const today = dayKey(new Date());
  $('month-label').textContent = monthFormat.format(visibleMonth);
  slot.replaceChildren();
  const offset = (visibleMonth.getDay() + 6) % 7;
  for (let index = 0; index < offset; ++index) slot.append(element('span'));
  const lastDay = new Date(year, month + 1, 0).getDate();
  for (let day = 1; day <= lastDay; ++day) {
    const date = new Date(year, month, day, 12);
    const key = dayKey(date);
    const button = element('button', 'calendar-day', day);
    button.type = 'button';
    button.setAttribute('aria-label', dayFormat.format(date));
    button.setAttribute('aria-pressed', String(key === selected));
    if (key === today) button.setAttribute('aria-current', 'date');
    button.classList.toggle('has-events', eventDays.has(key));
    button.addEventListener('click', () => loadMiniDay(date, true));
    slot.append(button);
  }
  renderMiniEvents();
}

let pendingDayRefresh=null;
function refreshPendingDay() {
  const job=pendingDayRefresh;
  if(!job || job.account!==accountVersion || job.key!==dayKey(selectedDay)) {pendingDayRefresh=null;return;}
  if(backgroundPaused() || $('page-home').classList.contains('hidden')) return;
  pendingDayRefresh=null;
  loadMiniDay(selectedDay,false,0,true).catch(()=>{});
}
async function loadMiniDay(date, focus = false, direction = 0, fromPush=false) {
  if(!fromPush) pendingDayRefresh=null;
  const version = ++dayVersion, account=accountVersion, unlock=focus || direction ? holdStandardRead() : ()=>{};
  selectedDay = date;
  const key = dayKey(date);
  const cached = dayCache.get(key);
  selectedDayEvents = cached ?? null;
  const days = $('mini-days');
  if (focus) {
    for (const button of days.querySelectorAll('button')) {
      button.setAttribute('aria-pressed', String(Number(button.textContent) === date.getDate()));
    }
    days.querySelector('[aria-pressed=true]')?.focus({preventScroll: true});
    if (cached) renderMiniEvents();
  } else {
    renderMiniCalendar();
  }
  if (direction) {
    revealContent($('month-label'));
    // Sweep across weekday columns without moving the date glyphs.
    Array.from(days.children).forEach((cell, index) => {
      if (cell.tagName === 'BUTTON') revealContent(cell, (direction > 0 ? index % 7 : 6 - index % 7) * 24);
    });
  }
  if (cached && (focus || direction)) revealContent($('mini-events'));
  if (!cached) empty($('mini-events'), serverLoading);
  try {
    const time = Math.round(date.getTime() / 1000);
    const url = 'https://sdo.i-spo.ru/calendar/view.php?view=day&time=' + time;
    const result = (focus || direction)
      ? await window.pywebview.api.student_section('calendar_day','',url,true)
      : await idleDashboardRead(account,()=>window.pywebview.api.student_section('calendar_day','',url),
          ()=>version===dayVersion && (!fromPush || !$('page-home').classList.contains('hidden')));
    if (!result && fromPush && version===dayVersion && account===accountVersion) pendingDayRefresh={key,account};
    if (!result || version !== dayVersion || account!==accountVersion) return;
    if (!result.ok) throw Error(result.error);
    selectedDayEvents = result.data.events || [];
    dayCache.delete(key);
    dayCache.set(key, selectedDayEvents);
    scheduleHomeCache();
    renderMiniEvents();
    if (!cached && (focus || direction)) revealContent($('mini-events'));
  } catch (error) {
    if (version === dayVersion && !cached) empty($('mini-events'), error.message);
  } finally {unlock();}
}

async function openCurriculumCourse(item, verifiedTopics=null) {
  if (submittingWork || !canOpenPlanItem(item)) return;
  // The bridge revalidates this exact live course/semester before returning any topics.
  // Never prefetch every other semester in front of this click. Cache-only rows cannot reach here.
  const current = document.querySelector('.page:not(.hidden)');
  if (current && current.id !== 'page-course') courseReturnPage = current.id.slice(5);
  showPage('course');
  return selectCourse(item,false,verifiedTopics);
}

let displayedCourse = null;
async function selectCourse(course, keepVisible = false, verifiedTopics=null, bookmark=false) {
  const version = ++topicVersion, account=accountVersion;
  bookmark=bookmark || course.bookmarkView===true;
  if (!canOpenPlanItem(course) && !bookmark) { empty($('assignment-list'), 'Учебный план не подтверждает доступ к этому курсу.'); return; }
  displayedCourse = course;
  logAction('course');
  $('course-heading').textContent = course.title;
  if (!keepVisible) empty($('assignment-list'), 'Загружаю темы…');
  const id = new URL(course.url).searchParams.get('id') || course.id;
  const release=holdStudyNavigation('course');
  let result, onlyPending;
  try {
    const api=window.pywebview.api;
    const read=verifiedTopics ? Promise.resolve({ok:true,data:verifiedTopics}) : api.open_saved_link && course.semester
      ? api.open_saved_link(homeCacheOwner,String(course.program),String(course.semester),{kind:'course',title:course.title,courseId:String(course.course_id || id)}).then(r=>r?.ok && r.data?.direct ? {ok:true,data:r.data.topics} : r)
      : api.topics(course.url);
    [result,onlyPending]=await Promise.all([read,api.course_filter(id)]);
  } catch {
    if(version===topicVersion && account===accountVersion) empty($('assignment-list'),'Не удалось загрузить курс.');
    return;
  } finally {release();}
  if (version !== topicVersion || account!==accountVersion || $('page-course').classList.contains('hidden')) return;
  if (!canOpenPlanItem(course)) {
    // A concurrent plan response may replace row object identities while a click is pending.
    course=(homePlanCache.get(String(course.program))||[]).find(r=>r.semester===course.semester && r.url===course.url && canOpenPlanItem(r)) || course;
  }
  if (!result.ok || (!canOpenPlanItem(course) && !bookmark) || !result.data) {
    if(result.denied===true && canOpenPlanItem(course)) {
      course.accessible=false;course.url='';planTimes.delete(String(course.program));
      paintCourseCatalog();showHomeLearning($('nav-program').value);
    }
    empty($('assignment-list'), result.error || 'Доступ к курсу не подтверждён.'); return;
  }
  displayedCourse=course;
  const readOnly = result.data.readOnly === true || course.readOnly === true || course.status === 'completed';
  if (result.data.progress && canOpenPlanItem(course)) {
    dirtyProgress.delete(courseKey(course.url));
    const entry = progressRows.get(courseKey(course.url));
    if (entry) {
      entry.dirty = false;
      pendingProgress.delete(entry);
    }
    saveProgress(course.url, result.data.progress);
  }
  if (!result.data.items.length) { empty($('assignment-list'), 'СДО не вернула темы курса.'); return; }
  const topics = result.data.items.map(item => ({...item, url:readOnly ? '' : item.url, description:materialLabels[item.kind] || ''}));
  const reference = {course, topics};
  renderCourse(topics, id, readOnly ? false : onlyPending, async (url, title, item) => {
    if (submittingWork) return;
    const section = materialSection(url);
    const job = workAddress(section, title, url);
    const activity = isCourseActivity(item) || Boolean(job);
    const progId = String(course.program || '');
    const sem = String(course.semester || '');
    const known = homePlanCache.get(progId) || [];
    const allowed = known.find(r => r.title === course.title && String(r.semester) === sem && courseKey(r.url) === courseKey(course.url) && canOpenPlanItem(r));
    const knownState = planMeta.get(progId)?.semesters?.find(r => String(r.semester) === sem)?.status;
    if (bookmark && !allowed) {
      if (['loaded', 'locked', 'empty'].includes(knownState)) {
        const reading = startReaderEntry(section, title, '', '', null);
        ++readerVersion;
        showReaderShell(reading);
        $('reader-status').textContent = 'Учебный план не подтвердил доступ к этому материалу.';
        return;
      }
      if (activity) {
        if (job && (updateRequired() || updateInstalling) &&
            !activeReadings().some(entry => activeReading(entry) && sameActivity(entry, job))) {
          forbidNewWork();
          return;
        }
        const reading = startReaderEntry(section, title, '', '', null);
        const verifyVersion = ++readerVersion;
        showReaderShell(reading);
        const token = savedClickSequence;
        const account = accountVersion, owner = homeCacheOwner;
        const api = window.pywebview?.api;
        if (!api?.saved_plan_target || !owner || !progId || !sem) {
          $('reader-status').textContent = 'Подождите подтверждения доступа к дисциплине.';
          return;
        }
        $('reader-status').textContent = 'Проверяю доступ к заданию…';
        const cid = String(course.course_id || id);
        const verifyKey = JSON.stringify(['activity-verify', account, progId, sem, course.title, cid]);
        const release = holdStudyNavigation('reader');
        const current = () => account === accountVersion && owner === homeCacheOwner && token === savedClickSequence &&
          verifyVersion === readerVersion && !$('page-reader').classList.contains('hidden') && readerHistory.at(-1) === reading;
        const existing = pendingSavedTargets.get(verifyKey);
        const request = existing?.request || api.saved_plan_target(owner, progId, sem, {
          kind: 'course', title: course.title, courseId: cid,
        }, false);
        pendingSavedTargets.set(verifyKey, {request, token});
        try {
          const result = await request;
          if (account !== accountVersion || owner !== homeCacheOwner) return;
          if (!result?.ok) throw Error(result?.error || 'Не удалось проверить доступ к заданию.');
          const scope = result.data;
          const rows = applyVerifiedSemesterScope(progId, sem, scope);
          const live = Number.isInteger(scope.index) && scope.index >= 0 && scope.items[scope.index];
          const verified = live && rows.find(r => r === live || (r.program === live.program &&
            String(r.semester) === String(live.semester) && r.title === live.title &&
            r.url === live.url && r.teacher_url === live.teacher_url));
          if (!verified || verified.title !== course.title || !relevantCourse(verified) ||
              !canOpenPlanItem(verified) || courseKey(verified.url) !== courseKey(course.url)) {
            throw Error('Учебный план не подтвердил доступ к этому заданию.');
          }
          if (displayedCourse === course) displayedCourse = verified;
          if (!current()) return;
          if (parkedQuiz && section === 'material') {
            const parkedJob = workAddress(parkedQuiz.reading.section, parkedQuiz.reading.title, parkedQuiz.reading.originalUrl || parkedQuiz.reading.url);
            if (parkedJob?.quiz && job?.quiz && sameActivity(parkedJob, job)) {
              readerHistory.pop(); release(); restoreQuiz(); return;
            }
          }
          const stored = [...pausedDrafts].find(([entry]) => entry.section === section && [entry.url, entry.originalUrl].includes(url));
          if (stored) {
            readerHistory.pop(); release(); paintReaderSnapshot(stored[1]); return;
          }
          reading.url = reading.originalUrl = url;
          reading.reference = reference;
          release();
          renderReader();
          return;
        } catch (error) {
          if (current()) $('reader-status').textContent = error?.message || 'Не удалось проверить доступ к заданию.';
          return;
        } finally {
          if (pendingSavedTargets.get(verifyKey)?.request === request) pendingSavedTargets.delete(verifyKey);
          release();
        }
      }
    }
    openMaterial(url, title, activity ? reference : null);
  }, keepVisible);
  if (readOnly) {
    $('assignment-list').querySelector('.course-filter')?.remove();
    $('assignment-list').prepend(element('p','muted','Дисциплина сдана. Темы доступны для просмотра без повторной сдачи.'));
  } else if (result.data.overview.length) {
    const overview = element('section', 'course-overview');
    overview.append(element('h3', '', 'О дисциплине'));
    for (const block of result.data.overview) overview.append(renderSourceNode(block));
    $('assignment-list').prepend(overview);
  }
  if (!keepVisible) revealContent($('assignment-list'));
}
let curriculumLoaded = '';
let curriculumVersion = 0;
async function loadCurriculum(selectedProgram = '') {
  const selector = $('curriculum-program');

  curriculumLoaded = '';
  const version = ++curriculumVersion;
  const initial=selectedProgram || selector.value || $('nav-program').value;
  const show=paintCurriculumSelection;
  show(initial);
  if(!selector.options.length && cachedPrograms.length) paintPrograms(selector,cachedPrograms);
  try {
    if(!selector.options.length && !await catalogSlot(accountVersion)) return;
    if(version!==curriculumVersion) return;
    await fillPrograms(selector);
  } catch(error) { if(version===curriculumVersion) show(initial,!(error instanceof DeferredStudyRead));return; }
  if(version!==curriculumVersion) return;
  if(selectedProgram) selector.value=selectedProgram;
  const program=selector.value;
  try {
    await requestProgramPlan(program);
    if(version!==curriculumVersion || program!==selector.value) return;
    curriculumLoaded=program;
    if(program===$('nav-program').value) showHomeLearning(program);
    show(program);
  } catch (error) { if(version===curriculumVersion) show(program,!(error instanceof DeferredStudyRead)); }
}

function paintCurriculumSelection(program,failure=false) {
  const select=$('curriculum-semester'),list=$('curriculum-list'),view=displayPlan(program),meta=planMeta.get(program);
  if(select.dataset.program!==program) {select.value='';select.dataset.program=program || '';}
  setPlanOptions(select,semesterChoices([{meta,rows:view.rows}]));
  if(!Array.isArray(view.rows)) {empty(list,failure?'Учебный план недоступен.':'Загружаю учебный план…');return;}
  const sem=select.value,period=sem && meta?.semesters?.find(s=>String(s.semester)===sem);
  if(period && ['locked','unavailable','empty'].includes(period.status)) {
    const box=element('section','plan-course-note');
    const message=period.status==='locked' ? (period.message || 'Доступ закрыт.') :
      period.status==='empty' ? 'В этом семестре нет дисциплин.' : 'Не удалось загрузить этот семестр.';
    box.append(element('strong','',semesterLabel(period)),element('p','muted',message));list.replaceChildren(box);return;
  }
  const rows=sem ? view.rows.filter(r=>!r.student_card && !r.start_program && String(r.semester)===sem)
    : [...view.rows.filter(r=>r.student_card || r.start_program),...eligibleProgressRows(view.rows)];
  paintCurriculum(list,rows,sem?'В этом семестре нет подтверждённых дисциплин.':'Нет актуальных дисциплин или задолженностей.');
  if(view.used && (failure || planFailures.has(program))) {
    const note=element('p','muted','Не удалось обновить.');note.title='Последние данные: '+new Date(view.time).toLocaleString('ru-RU');
    list.prepend(note);
  }
}
function paintCurriculum(list, items,emptyText) {
  list.replaceChildren();
  for (const item of orderedPlan(items)) {
    if (item.student_card) { list.append(studentCardBanner(item.student_card)); continue; }
    if (item.start_program) { list.append(startProgramButton(item)); continue; }
    const card = element('article', 'course-card curriculum-card');
    if (item.status === 'completed') card.classList.add('course-card-completed');
    const mark = item.teacher_avatar
      ? teacherPhoto(item.teacher_avatar, 'course-mark teacher-avatar')
      : element('div', 'course-mark', '◈');
    const title=planTitle(item);
    if(item.status==='completed' && title.tagName!=='A') title.classList.add('curriculum-closed-title');
    card.append(mark,title);
    if (item.semester) card.append(element('small','',semesterLabel(item)));
    if (item.teacher) {
      const teacher = element('p', '', 'Преподаватель: ');
      teacher.append(curriculumTeacher(item));
      card.append(teacher);
    }
    if (item.hours) card.append(element('small', '', 'Часы: ' + item.hours));
    if (item.control) card.append(element('small', '', 'Форма контроля: ' + item.control));
    card.append(element('small','', item.grade || statusLabel(item)));
    list.append(card);
  }
  if (!list.childElementCount) empty(list,emptyText);
}
async function signedIn(result) {
  const account = ++accountVersion;
  messagesRead=notificationRead=null;publishedNotifications=false;pendingDayRefresh=null;pendingNotificationWrites.clear();
  if(homeCacheOwner && homeCacheOwner!==result.username) $('app').classList.add('hidden');
  clearTimeout(cacheTimer);
  homeCacheOwner = ''; overallSnapshot = null; overallPhase = 'initial'; overallProgramsConfirmed = false;
  planPresentation.clear(); syncedTeachers.clear(); cachedConversations = []; teachersSyncComplete = false; clearQuizTimer(); pendingQuizFocus = null; resetStudyLane(); programsUnavailable=false; overallNoActive=false;
  ++progressRun; progressLoading = false;
  paintOverallProgress();
  programRequest = null;
  for (const map of [planRequests,planTimes,planFailures,courseFailures,dirtyProgress,planMeta,verifiedClicks]) map.clear();
  document.querySelector('.student-card-dialog[open]')?.close();
  homePlanCache.clear(); progressRows.clear(); progressCache.clear(); $('home-plan').replaceChildren();
  $('home-progress').replaceChildren(); $('home-plan-cache-state').classList.add('hidden');
  $('home-semester').replaceChildren(); $('home-semester-badge').classList.add('hidden');
  const cache = await window.pywebview.api.load_home_cache?.(result.username).catch(() => ({})) || {};
  if (account !== accountVersion) return;
  cancelPendingDraft();
  courseGrades.clear();
  homeCacheOwner = result.username;
  $('nav-program').replaceChildren();
  clearInterval(progressRefresh);
  progressRefresh = setInterval(()=>{
    if(!homeCacheOwner || backgroundPaused()) return;
    if(!$('page-home').classList.contains('hidden')) {queueProgress();return;}
    const stale=id=>id && Date.now()-(planTimes.get(id)||0)>=progressFreshMs &&
      (!planFailures.has(id) || Date.now()-planFailures.get(id)>=planFailureRetryMs);
    if(!$('page-courses').classList.contains('hidden') && cachedPrograms.some(p=>stale(String(p.id)))) refreshCourseCatalog();
    else if(!$('page-curriculum').classList.contains('hidden') && stale($('curriculum-program').value)) loadCurriculum($('curriculum-program').value);
  },120_000);
  cachedPrograms = Array.isArray(cache.programs) ? cache.programs.filter(p=>p && p.id != null) : [];
  overallSnapshot = restoreOverall(cache.overallProgress,overallProgramIds());
  paintOverallProgress();
  restorePlanPresentation(cache.planPresentation);
  if (cache.syncedTeachers?.schema === 1 && Array.isArray(cache.syncedTeachers.items)) {
    const allowedPrograms = new Set(overallProgramIds());
    for (const item of cache.syncedTeachers.items) {
      const uid = String(item?.userId || '');
      const name = safeSavedText(item?.name, 160);
      const profileUrl = safeBookmark(item?.profileUrl, 'teacher', uid) ? item.profileUrl : '';
      const progs = Array.isArray(item?.programs) ? item.programs.filter(p => allowedPrograms.has(String(p))).map(String) : [];
      const subjects = Array.isArray(item?.subjects) ? item.subjects.map(s => safeSavedText(s, 200)).filter(Boolean).slice(0, 30) : [];
      const avatar = safeAvatarUrl(item?.avatar);
      if (/^[1-9]\d{0,15}$/.test(uid) && name && profileUrl && progs.length) {
        syncedTeachers.set(uid, {userId: uid, name, profileUrl, subjects, programs: progs, ...(avatar ? {avatar} : {})});
      }
    }
  }
  syncCurriculumTeachers();
  seedSavedOverall();
  cachedPanels = cache.panels || {};
  cachedProfile = cache.profile || null;
  sectionCache.clear();
  $('course-program').replaceChildren(); $('course-semester').value='';
  $('curriculum-semester').value='';delete $('curriculum-semester').dataset.program;
  homePlanCache.clear(); // A remembered URL is not permission for this session.
  for (const [map, entries] of [[dayCache, cache.days], [progressCache, cache.progress]]) {
    map.clear();
    for (const [key, value] of entries || []) {
      const restored = map === progressCache ? courseKey(key) : String(key);
      if (restored) map.set(restored, value);
    }
  }
  model = {events: [], deadlines: [], notifications: [], ...result.data, ...cachedPanels.calendar, ...cachedPanels.deadlines};
  const name = result.data.profile?.name || result.username;
  const [surname, personal, patronymic] = name.trim().split(/\s+/);
  const initials = [personal, patronymic].filter(Boolean).map(word => Array.from(word)[0].toUpperCase() + '.');
  $('account-name').textContent = initials.length ? [surname, initials.join('')].join(' ') : name;
  $('account-name').title = name;
  const accountSummary = titleBar.querySelector('.account-menu > summary');
  accountSummary.title = 'Аккаунт: ' + name;
  accountSummary.setAttribute('aria-label', accountSummary.title);
  $('account-avatar').textContent = (personal || name).charAt(0).toUpperCase();
  $('client-caption').classList.remove('hidden');
  document.querySelector('.app-header').append(document.querySelector('.window-controls'));
  $('login').classList.add('hidden'); $('app').classList.remove('hidden');
  fitTitleBar();
  $('password').value = '';
  if (cachedPrograms.length) {
    paintPrograms($('nav-program'), cachedPrograms);
    $('nav-program-label').classList.remove('hidden');
    showProgramName();
    showHomeLearning($('nav-program').value);
  }
  render();
  selectedDayEvents = dayCache.get(dayKey(selectedDay)) ?? null;
  renderMiniCalendar();
  if (cachedProfile) rememberProfile(cachedProfile);
  else if (model.profile?.avatar) $('account-avatar').replaceChildren(teacherPhoto(model.profile.avatar));
  refreshSignedIn(account, result.cached_dashboard).catch(() => {});
  const lastPage = sessionStorage.getItem('osek-page');
  if (lastPage && document.getElementById('page-' + lastPage)) showPage(lastPage);
  else showPage('home');
  refreshUpdateDisplay().catch(() => {});
}

async function refreshSignedIn(account, cachedDashboard) {
  const unlock=holdStandardRead();
  try {
    // One account-scoped native worker performs the initial reads as well as the ten-minute cadence.
    // No browser interval, hence no duplicate poll after minimising/restoring or switching views.
    if (window.pywebview.api.begin_inbox_sync) {
      Promise.resolve(window.pywebview.api.begin_inbox_sync(homeCacheOwner)).catch(()=>{});
    }
    if (cachedDashboard) {
      const result=await idleDashboardRead(account,()=>window.pywebview.api.refresh());
      if (!result || account!==accountVersion) return;
      if (result.ok) {
        model={...model,...result.data,...cachedPanels.calendar,...cachedPanels.deadlines,
          ...(publishedNotifications?{notifications:model.notifications,unread_notifications:model.unread_notifications}:{})};
        render(publishedNotifications);
      }
    }
    scheduleHomeCache();
    await loadDashboardPanels(account);
    if (!await backgroundSlot(account)) return;
    await loadAccountAvatar(account).catch(()=>{});
    if (account!==accountVersion) return;
    // The native upcoming-events snapshot drives the calendar. Only older bridges need an extra
    // initial detail read here. On every bridge selecting a date fetches that date immediately.
    if (!window.pywebview.api.begin_inbox_sync) loadMiniDay(selectedDay).catch(()=>{});
  } catch { /* An independent dashboard service is not a prerequisite for the plan. */ } finally {unlock();}
  if (account===accountVersion && await renderHomePrograms()!==false && account===accountVersion) await loadHomePlan();
}

async function loadDashboardPanels(account) {
  const api = window.pywebview.api;
  if (!api.dashboard_panel) return;
  // Older compatible bridges have no native inbox registration; keep their original first read.
  const panels=api.begin_inbox_sync?[]:['calendar','notifications'];
  for (const panel of panels) {
    if (account !== accountVersion) break;
    try {
      const result = await idleDashboardRead(account,()=>api.dashboard_panel(panel,true));
      if (!result || account !== accountVersion) break;
      if (!result.ok) throw Error(result.error);
      Object.assign(model, result.data);
      if (panel !== 'notifications') { cachedPanels[panel] = result.data; scheduleHomeCache(); }
      if (panel === 'calendar') renderMiniCalendar();
      if (panel === 'notifications') {renderNotificationCount();renderItems($('notifications-list'),model.notifications,'notification');}
    } catch (error) {
      if (account !== accountVersion) break;
      if (panel === 'notifications') empty($('notifications-list'), error.message);
    }
  }
}

async function loadAccountAvatar(version) {
  const result = await idleDashboardRead(version,()=>window.pywebview.api.student_section('profile'));
  if (!result || version !== accountVersion || !result.ok) return;
  rememberProfile(result.data);
}

function rememberProfile(data) {
  cachedProfile = data;
  scheduleHomeCache();
  if (!data?.identity?.avatar) return;
  const image = element('img');
  image.src = data.identity.avatar;
  image.alt = '';
  $('account-avatar').replaceChildren(image);
}

let appStarted = false;
let startupChecking = false;
async function startupMetadata() {
  const startupDeadline=performance.now()+12000;
  await showReleaseStatus().catch(() => {});
  // Metadata may not have arrived yet just after the frozen process starts.
  // Wait briefly for the first check, never for a network request forever.
  const loginButton=$('login-form').querySelector('[type=submit]');
  if (updateState.supported === true && updateState.checked === false && !updateRequired() && !updateState.error) {
    loginButton.disabled=true;
    $('login-status').textContent='Проверяю обновления ОСЭК…';
    try {
      while (performance.now()<startupDeadline && updateState.checked === false &&
             !updateRequired() && !updateState.error) await new Promise(resolve=>setTimeout(resolve,100));
    } finally {loginButton.disabled=false; $('login-status').textContent='';}
  }
}
async function init() {
  if (appStarted) return; // a second bridge-ready event must not duplicate resume/installation.
  appStarted=true;
  startupChecking=true;
  logAction('startup', 'bridge_ready');
  requestAnimationFrame(() => requestAnimationFrame(() => logAction('startup', 'frame_ready')));
  const localSettings = await window.pywebview.api.settings().catch(()=>null);
  const settings = localSettings || {};
  logAction('startup', 'settings_ready');
  nativeDrag = settings.nativeDrag === true;
  // Recover native state after a reload; a newer window event takes precedence.
  if (typeof settings.maximized === 'boolean' && !$('window-maximize').hasAttribute('data-maximized')) {
    window.setWindowMaximized(settings.maximized);
  }
  $('notification-sounds').checked = settings.sounds === true;
  applyAppearance(settings.theme);
  savedAppearance = document.body.dataset.theme;
  // A loaded HTML frame is not a successful upgraded application. Confirm
  // only a working local settings bridge and rendered UI, never wait for SDO.
  if (localSettings && localSettings.ok !== false && typeof localSettings.theme === 'string') {
    try { await window.pywebview.api.log_event?.('startup','interface_ready'); } catch { /* No success marker if the bridge failed. */ }
  }
  // A local status read, not a blocking network check. An offline bridge or
  // a never-resolving download must not lock login. A known update takes
  // precedence on this device even before credentials/resume are requested.
  await startupMetadata().finally(()=>{startupChecking=false;});
  while (updateRequired() || updateInstalling) await new Promise(resolve=>setTimeout(resolve,150));
  const result = await window.pywebview.api.bootstrap();
  // A verified update may have arrived while the credentials store opened.
  // Never start a new SDO resume request behind the mandatory installer.
  while (updateRequired() || updateInstalling) await new Promise(resolve=>setTimeout(resolve,150));
  logAction('startup', 'bootstrap_ready');
  $('username').value = result.username || '';
  if (result.saved) {
    const done = holdUpdate();
    try {
      $('resume-state').classList.remove('hidden'); $('login-form').classList.add('hidden');
      const resumed = await window.pywebview.api.resume();
      $('resume-state').classList.add('hidden'); $('login-form').classList.remove('hidden');
      if (resumed.ok) await signedIn(resumed);
      else $('login-status').textContent = resumed.error || 'Не удалось войти автоматически';
    } finally {done();}
  }
  releaseUIReady = true;
  pollReleaseNotice();
  $('log-path').textContent = await window.pywebview.api.get_log_path();
}

const updateStatus = $('settings-update-status');
const retryUpdate = $('check-for-update');
const installUpdate = $('install-update');
const updateDialog = $('update-dialog');
const updateContinue = $('update-continue');
let updateState = {};
let updateInstalling = false;
let updateInstallError = '';
let updatePoll = null;
let updateClock = 0;
let nextInstallTry = 0;
let updateRefresh = false;
let waitingSince = 0;
let stalledVersion = '';
let updateTickQueued = false;
let protectedCalls = 0;
let releaseUIReady = false;
const updatePendingText = 'Доступно обновление. Сначала завершите текущую работу.';

function updateRequired() {
  return !updateInstallError && !updateState.error && updateState.supported !== false &&
    Boolean(updateState.ready || (updateState.working && updateState.version && updateState.version !== stalledVersion));
}
function workAddress(section,title,url) {
  if (section !== 'material') return null;
  try {
    const address = new URL(url);
    const kind = address.pathname.match(/^\/mod\/([^/]+)\//)?.[1];
    if (!activityModules.has(kind) && !isCourseActivity({kind, title:title||''}) &&
        !/^(?:контрольная|самостоятельная|аттестационная)\s+работа(?:\s|:|$)/i.test(title||'')) return null;
    return {kind, url:address, quiz:kind === 'quiz', attempt:address.searchParams.get('attempt'),
      module:address.searchParams.get('cmid') || address.searchParams.get('id')};
  } catch {return null;}
}
function activeReading(reading) {
  if (!reading) return false;
  const job = workAddress(reading.section,reading.title,reading.url);
  if (!job) return Boolean(reading.editableWork && !reading.workSaved);
  return Boolean(job && (job.quiz
    ? !reading.attemptFinished && /\/(?:startattempt|attempt|summary)\.php$/.test(job.url.pathname)
    : !reading.workSaved));
}
function sameActivity(reading, candidate) {
  if (!reading || !candidate) return false;
  for (const raw of [reading.originalUrl, reading.url]) {
    const job=workAddress(reading.section,reading.title,raw);
    if (!job || job.kind !== candidate.kind || job.url.origin !== candidate.url.origin) continue;
    if (job.attempt && candidate.attempt) return job.attempt === candidate.attempt;
    if (job.module && job.module === candidate.module || job.url.href === candidate.url.href) return true;
  }
  return false;
}
function activeReadings() {
  return [readerHistory.at(-1), quickReturn?.reader?.history?.at(-1), quizSession, parkedQuiz?.history?.at(-1)].filter(Boolean);
}
function workBlocksUpdate() {
  if (quizSession || parkedQuiz || pausedDrafts.size || submittingWork || activeReadings().some(activeReading)) return 'Завершите открытую учебную работу.';
  if (protectedCalls || activityRequests || pendingReferenceSections.size || questionAIPending || documentBusy) return 'Дождусь окончания текущей операции.';
  const teacherDraft = ':is(.activity-form textarea[aria-label="Вопрос преподавателю"])';
  if ($('message-text').value.length || [...document.querySelectorAll(teacherDraft),
    ...(quickReturn?.reader?.body || []).flatMap(node => [...(node.querySelectorAll?.(teacherDraft)||[])])].some(field=>field.value.length))
    return 'Отправьте или очистите черновик сообщения.';
  if ($('ai-key').value || $('ai-name').value) return 'Сохраните или очистите поля подключения ИИ.';
  if (document.querySelector('dialog[open]:not(#update-dialog):not(#release-notice)')) return 'Закройте открытое окно, когда закончите.';
  return '';
}
function queueUpdateSync() {
  notifyStudyLane();
  if (!updateRequired() || updateTickQueued) return;
  updateTickQueued = true;
  queueMicrotask(() => {updateTickQueued=false; syncUpdateGate();});
}
function holdUpdate() {
  ++protectedCalls;
  let released = false;
  return () => {if (!released) {released = true; --protectedCalls; queueUpdateSync();}};
}
function forbidNewWork() {
  if (!updateRequired() && !updateInstalling) return false;
  syncUpdateGate();
  return true;
}
const updateSizeFormat = new Intl.NumberFormat('ru-RU',{maximumFractionDigits:1});
function updateSize(bytes) {
  const scale = bytes >= 1048576 ? 1048576 : bytes >= 1024 ? 1024 : 1;
  return updateSizeFormat.format(bytes/scale) + ' ' + (scale===1048576?'МиБ':scale===1024?'КиБ':'Б');
}
function updatePhase(state) {
  const phase = state.phase || 'download';
  const names = {prepare:'Подготовка',download:'Скачивание',verify:'Проверка архива',install:'Установка',waiting:'Ожидание'};
  const received = Number.isSafeInteger(state.received) && state.received >= 0 ? state.received : null;
  const total = Number.isSafeInteger(state.total) && state.total > 0 ? state.total : null;
  // The number describes bytes downloaded, never completion of installation.
  const pct = phase === 'download' && received !== null && total !== null && received <= total
    ? Math.floor(100 * received / total) : null;
  const amount = phase === 'download' && received !== null
    ? (total !== null ? updateSize(received)+' из '+updateSize(total) : 'Скачано '+updateSize(received)) : '';
  return {phase,name:names[phase] || names.prepare,pct,amount};
}
function paintUpdateMeter(meter, info) {
  meter.classList.toggle('indeterminate', info.pct === null);
  if (info.pct === null) {
    meter.removeAttribute('aria-valuenow');
    meter.firstElementChild.style.removeProperty('width');
  } else {
    meter.setAttribute('aria-valuenow',String(info.pct));
    meter.firstElementChild.style.width=info.pct+'%';
  }
  meter.setAttribute('aria-valuetext',[info.name, info.pct === null ? '' : info.pct+'%', info.amount].filter(Boolean).join(', '));
}
function transferMessage(info,version) {
  if (info.phase==='verify') return 'Проверяю контрольную сумму архива перед установкой.';
  if (info.phase==='prepare') return 'Проверяю, есть ли версия '+version+' на устройстве.';
  return 'После скачивания проверю файлы и перезапущу ОСЭК.';
}
function showUpdateDialog(message, failed=false, state=updateState) {
  const info=updatePhase(state);
  $('update-version-label').textContent = state.version ? 'Версия '+releaseLabel(state.version) : '';
  if ($('update-dialog-status').textContent!==message) $('update-dialog-status').textContent = message;
  $('update-readout').classList.toggle('hidden',failed);
  $('dialog-update-progress').classList.toggle('hidden', failed);
  if (!failed) {
    $('update-phase').textContent = info.name + (info.pct === null ? '' : ' · '+info.pct+'%');
    $('update-amount').textContent=info.amount;
    paintUpdateMeter($('dialog-update-progress'),info);
  }
  updateContinue.classList.toggle('hidden', !failed);
  if (!updateDialog.open) updateDialog.showModal();
}
function syncUpdateGate() {
  const required = updateRequired(), version = releaseLabel(updateState.version);
  const blocked = (required || updateState.ready) && workBlocksUpdate();
  const error = updateInstallError || updateState.error || (stalledVersion && stalledVersion === updateState.version && !updateState.ready
    ? 'Загрузка не завершилась. Можно продолжить работу и проверить обновление позже.' : '');
  const banner = $('update-waiting');
  const info=updatePhase(updateState);
  const wait = required && blocked ? (updateState.ready ? 'Версия '+version+' готова. ' :
    info.name+' версии '+version+' в фоне. ') + blocked : '';
  const waitText=$('update-waiting-text');
  if (waitText.textContent !== wait) waitText.textContent = wait;
  banner.classList.toggle('hidden',!wait);
  if (wait) {
    const meter=$('update-inline-meter');
    meter.classList.toggle('hidden', Boolean(updateState.ready));
    $('update-inline-detail').textContent=updateState.ready ? '' :
      [info.pct===null?'':info.pct+'%',info.amount].filter(Boolean).join(' · ');
    if (!updateState.ready) paintUpdateMeter(meter,info);
  }
  retryUpdate.disabled = updateRefresh || updateInstalling || Boolean(updateState.working && !error);
  installUpdate.classList.toggle('hidden',!updateState.ready || !error);
  installUpdate.disabled = Boolean(blocked || updateInstalling || updateRefresh);
  updateStatus.textContent = error || wait || (updateState.ready ? 'Версия ' + version + ' готова к установке.' :
    updateState.working ? (updateState.version ? info.name+(info.amount?' · '+info.amount:'…') : 'Проверяю обновления…') : updateState.supported === false ?
    'Автообновление доступно в установленной версии приложения.' : updateState.checked === false ? 'Проверяю обновления…' : 'Доступных обновлений нет.');
  if (updateInstalling) return;
  if (!required) {
    if (updateDialog.open && updateContinue.classList.contains('hidden')) {
      if (error) showUpdateDialog(error,true); else updateDialog.close();
    }
    return;
  }
  if (blocked) {
    if (updateDialog.open) updateDialog.close();
    return;
  }
  if (updateState.ready) {installReadyUpdate();return;}
  showUpdateDialog(transferMessage(info,version));
}
updateDialog.addEventListener('cancel', event => {if (updateContinue.classList.contains('hidden')) event.preventDefault();});
updateContinue.addEventListener('click', () => updateDialog.close());
async function installReadyUpdate() {
  if (!updateState.ready || !updateRequired() || workBlocksUpdate() || updateInstalling || Date.now() < nextInstallTry) return;
  // Atomic JS handoff: block all UI interaction before the first await. No
  // polling/auth callback or late click can submit a second installation.
  updateInstalling = true;
  installUpdate.disabled = retryUpdate.disabled = true;
  showUpdateDialog('Готовлю файлы к замене. ОСЭК ненадолго закроется и запустится снова.', false, {...updateState,phase:'install'});
  try {
    const result = await window.pywebview.api.install_update();
    if (result?.ok) return;
    if (result?.deferred) {
      // The native side still owns a save/attachment operation. Its finally
      // block will release it; poll again, but never stack install requests.
      nextInstallTry=Date.now()+950;
      updateInstalling=false;
      showUpdateDialog('Дождусь завершения текущей операции перед перезапуском.',false,{...updateState,phase:'waiting'});
      return;
    }
    throw Error(result?.error || 'Не удалось установить обновление.');
  } catch (error) {
    updateInstalling = false;
    updateInstallError = error.message || 'Не удалось установить обновление.';
    syncUpdateGate();
    showUpdateDialog(updateInstallError,true);
  }
}
function acceptUpdateState(state) {
  if (updateInstalling || !state || typeof state !== 'object') return;
  if (state.version && updateState.version && state.version !== updateState.version) updateInstallError = '';
  if (state.working && state.version && !state.error) {
    if (updateState.version !== state.version || !waitingSince) waitingSince = Date.now();
    // Backend normally bounds downloads. A lost worker/bridge cannot lock
    // the UI forever; a later VERIFIED package restores the gate.
    if (Date.now() - waitingSince > 240000) stalledVersion = state.version;
  } else {waitingSince=0; stalledVersion='';}
  updateState = state;
  syncUpdateGate();
}
function refreshUpdateDisplay() {
  if (updateInstalling || !window.pywebview?.api?.check_for_update) return Promise.resolve();
  if (updatePoll) return updatePoll;
  updatePoll=(async()=>{
    let timer;
    try {
      const timeout = new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('Менеджер обновлений не отвечает.')),4500);});
      const state=await Promise.race([Promise.resolve().then(()=>window.pywebview.api.check_for_update()),timeout]);
      acceptUpdateState(state);
    } catch {acceptUpdateState({error:'Не удалось получить состояние обновления. Можно продолжить работу.'});}
    finally {clearTimeout(timer); updatePoll=null;}
  })();
  return updatePoll;
}
async function showReleaseStatus() {
  if (!updateClock) updateClock=setInterval(()=>{
    refreshUpdateDisplay();
    if (releaseUIReady) pollReleaseNotice();
  },1000);
  const version=window.pywebview.api.app_version?.();
  if (version) Promise.resolve(version).then(value=>{$('app-version').textContent=value;}).catch(()=>{});
  await refreshUpdateDisplay();
}
retryUpdate.addEventListener('click', async () => {
  if (updateRefresh || updateInstalling) return;
  updateRefresh=true;updateInstallError='';stalledVersion='';waitingSince=0;
  retryUpdate.disabled=true;
  try {
    await window.pywebview.api.refresh_update();
  } catch {acceptUpdateState({error:'Не удалось проверить обновления. Повторите попытку.'});}
  finally {updateRefresh=false;await refreshUpdateDisplay();}
});
installUpdate.addEventListener('click', () => {
  if (workBlocksUpdate() || updateInstalling) return;
  updateInstallError='';
  updateState={...updateState,error:''};
  installReadyUpdate();
});
document.addEventListener('click', event => {
  if (!readerHistory.at(-1)?.pendingTransfer) return;
  if (event.target.closest('.app-header .nav, .nav-popover button, #reader-back, #reader-quiz-results, #return-to-quiz, .internal-link')) {
    event.preventDefault(); event.stopImmediatePropagation();
  }
},true);
document.addEventListener('input', queueUpdateSync);
document.addEventListener('close',queueUpdateSync,true);

const releaseNotice = $('release-notice');
const noticeSeen = new Set();
let noticeWaiting = null;
let noticeAck = '';
let nextAckTry = 0;
let noticeRequest = false;
let nextNoticeRead = 0;
const releaseLabel = v => String(v ?? '').replace(/^v/i,'').replace(/^(\d+\.\d+)\.0$/,'$1');
function displayReleaseNotice(note) {
  if (!note || typeof note.id !== 'string' || !note.id || !note.toVersion || noticeSeen.has(note.id)) return;
  if (document.visibilityState === 'hidden' || document.querySelector('dialog[open]') ||
      updateInstalling || updateRequired() || workBlocksUpdate()) return;
  const from = releaseLabel(note.fromVersion), to = releaseLabel(note.toVersion);
  const range = $('release-range');
  const target = element('span','to-version',to);
  range.replaceChildren(element('span','',from ? 'Версия ' + from : 'Версия'));
  if (from) {
    const arrow = element('span','','→'); arrow.setAttribute('aria-hidden','true'); range.append(arrow);
  }
  range.append(target);
  range.setAttribute('aria-label', from ? 'Обновлено с версии ' + from + ' до ' + to : 'Версия ' + to);
  const lines = (Array.isArray(note.items) ? note.items : []).filter(v => typeof v === 'string' && v.trim()).slice(0,4);
  $('release-items').replaceChildren(...lines.map(line => element('li','',line)));
  const meta = !lines.length ? 'Описание изменений для этого обновления недоступно.' :
      note.partial ? 'Описание доступно не для всех версий.' : note.more > 0 ? 'Показаны основные изменения.' : '';
  $('release-meta').textContent = meta; $('release-meta').hidden = !meta;
  releaseNotice.showModal();
  // Dialog autofocus can jump to the last bullet at large text sizes. Keep
  // the heading in view and let Tab reveal the button when scrolling is needed.
  const focus = releaseNotice.scrollHeight > releaseNotice.clientHeight + 1 ? $('release-title') : $('release-done');
  focus.focus({preventScroll:true}); releaseNotice.scrollTop=0;
  noticeSeen.add(note.id);
  noticeAck = note.id;  // Acknowledge a displayed dialog, never a fetched but unseen receipt.
  noticeWaiting = null;
}
async function pollReleaseNotice() {
  if (noticeRequest || !window.pywebview?.api?.update_notice || document.visibilityState === 'hidden') return;
  noticeRequest = true;
  try {
    if (noticeWaiting) displayReleaseNotice(noticeWaiting);
    if (!noticeWaiting && !noticeSeen.size && Date.now() >= nextNoticeRead) {
      nextNoticeRead = Date.now() + 12000;
      const note = await window.pywebview.api.update_notice();
      if (note?.id && note.toVersion) {noticeWaiting = note; displayReleaseNotice(note);}
    }
    if (noticeAck && Date.now() >= nextAckTry) {
      const id=noticeAck;
      try {
        if (!(await window.pywebview.api.acknowledge_update_notice(id))?.ok) throw Error();
        if (id === noticeAck) noticeAck='';
        $('release-ack-status').hidden=true;
      } catch {
        logAction('ui_error','release_notice_ack_pending'); nextAckTry=Date.now()+10000;
        $('release-ack-status').hidden=false;
      }
    }
  } catch { /* Optional receipt unavailable; never hold up login or study. */ }
  finally { noticeRequest = false; }
}
$('release-done').addEventListener('click', () => releaseNotice.close());
releaseNotice.addEventListener('close', () => { pollReleaseNotice(); queueUpdateSync(); });

titleBar.addEventListener('focusout', event => {
  if (event.relatedTarget && !titleBar.contains(event.relatedTarget)) closeNavigation();
});

function fitNavigation(group) {
  const menu = group.querySelector('.nav-popover');
  const anchor = group.querySelector('summary').getBoundingClientRect();
  const width = document.documentElement.clientWidth, height = window.innerHeight;
  const x = group.classList.contains('account-menu') ? anchor.right - menu.offsetWidth : anchor.left;
  const top = Math.min(height - 6, Math.max(4, anchor.bottom + 5));
  menu.style.setProperty('--nav-x', Math.max(6, Math.min(x, width - menu.offsetWidth - 6)) + 'px');
  menu.style.setProperty('--nav-y', top + 'px');
  menu.style.setProperty('--nav-room', Math.max(0, height - top - 6) + 'px');
}
const refitOpenMenus = () => { for (const group of navGroups) if (group.open) fitNavigation(group); };
sectionNav.addEventListener('scroll', refitOpenMenus, {passive:true});
sectionNav.addEventListener('wheel', event => {
  if (!titleBar.hasAttribute('data-scroll-rail') || event.target.closest('.nav-popover') || event.ctrlKey || event.shiftKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return;
  const old = sectionNav.scrollLeft;
  sectionNav.scrollLeft += event.deltaY;
  if (sectionNav.scrollLeft !== old) event.preventDefault();
}, {passive:false});
// Secondary changes can alter the fit independently of window width (font
// loading, real names, accessibility text settings). Coalesce observations.
let navFitFrame = 0;
function queueTitleBarFit() {
  if (!navFitFrame) navFitFrame = requestAnimationFrame(() => { navFitFrame = 0; fitTitleBar(); });
}
if ('ResizeObserver' in window) {
  const headerObserver = new ResizeObserver(queueTitleBarFit);
  headerObserver.observe(titleBar);
  sectionButtons.forEach(button => headerObserver.observe(button));
}
if (document.fonts) document.fonts.ready.then(queueTitleBarFit);

for (const group of navGroups) {
  group.querySelector('summary').addEventListener('click', event => {
    event.preventDefault();
    if (document.activeElement instanceof HTMLSelectElement) document.activeElement.blur();
    closeNavigation(group);
    group.open = !group.open;
    if (group.open) fitNavigation(group);
  });
}
window.addEventListener('resize', queueTitleBarFit);
document.addEventListener('click', event => {
  if (!event.target.closest('.nav-group, #app-navigation')) closeNavigation();
});
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  const open = navGroups.find(group => group.open);
  if (open) {
    open.open = false;
    open.querySelector('summary').focus();
  }
});
function applyCourseFilter(){++savedClickSequence;paintCourseCatalog();}
$('course-program').addEventListener('change', () => { $('course-semester').value=''; applyCourseFilter(); });
$('course-semester').addEventListener('change',applyCourseFilter);
$('nav-program').addEventListener('change', () => {
  showProgramName();
  loadHomePlan();
});
$('course-back').addEventListener('click', () => showPage(courseReturnPage));
document.querySelectorAll('[data-page]').forEach(button => {
  button.addEventListener('click', () => {
    if (submittingWork) return;
    const page = button.dataset.page;
    if (button.classList.contains('quick-icon')) {
      const current = document.querySelector('.page:not(.hidden)').id.slice(5);
      if (current === page && quickReturn) {
        const previous = quickReturn;
        quickReturn = null;
        if (previous.page === 'reader' && restoreQuiz()) return;
        if (previous.reader) { paintReaderSnapshot(previous.reader); return; }
        showPage(previous.page);
        document.querySelector('main.content').scrollTop = previous.scroll;
        return;
      }
      quickReturn = {page: current, reader: current === 'reader' && !quizSession ? readerSnapshot() : null,
        scroll: document.querySelector('main.content').scrollTop};
    } else quickReturn = null;
    showPage(page, button.hasAttribute('data-program') ? $('nav-program').value : '');
  });
});
document.querySelectorAll('[data-section]').forEach(button => {
  button.addEventListener('click', () => !submittingWork && showResource(button.dataset.section, '', '', button.hasAttribute('data-program') ? $('nav-program').value : ''));
});
for (const [id, direction] of [['month-prev', -1], ['month-next', 1]]) {
  $(id).addEventListener('click', () => {
    visibleMonth = new Date(visibleMonth.getFullYear(), visibleMonth.getMonth() + direction, 1);
    loadMiniDay(new Date(visibleMonth.getFullYear(), visibleMonth.getMonth(), 1, 12), false, direction);
    $(id).focus();
  });
}
$('notification-sounds').addEventListener('change', async event => {
  const input = event.target;
  input.disabled = true;
  try {
    const result = await window.pywebview.api.set_notification_sounds(input.checked);
    if (!result.ok) throw Error(result.error);
  } catch (error) {
    input.checked = !input.checked;
    showMessage(error.message);
  } finally {
    input.disabled = false;
  }
});
$('resource-program').addEventListener('change', () => showResource(activeResource));
$('curriculum-semester').addEventListener('change', () => {
  ++savedClickSequence; // A late verified click must not navigate away from the newly selected semester.
  paintCurriculumSelection($('curriculum-program').value);
});
$('curriculum-program').addEventListener('change', () => {
  selectHomeProgram($('curriculum-program').value);
  loadCurriculum();
});
$('reader-exit-attempt')?.addEventListener('click', () => {
  if (submittingWork) return;
  if (!window.confirm('Выйти из текущей попытки? Несохранённые ответы будут сброшены. На сайте попытка останется в списке, пока не истечёт время или вы не вернётесь к ней.')) return;
  const targetPage = (readerHistory[0] || quizSession || parkedQuiz?.reading)?.returnPage || 'course';
  const scrollPos = (readerHistory[0] || quizSession || parkedQuiz?.reading)?.returnScroll || 0;
  if (quizSession) pausedDrafts.delete(quizSession);
  if (parkedQuiz?.reading) pausedDrafts.delete(parkedQuiz.reading);
  for (const r of readerHistory) pausedDrafts.delete(r);
  quizSession = null;
  parkedQuiz = null;
  clearQuizTimer();
  readerHistory.length = 0;
  updateQuizBanner();
  syncQuizResultsNavigation(null);
  notifyStudyLane();
  showPage(targetPage === 'reader' ? 'course' : targetPage);
  if (targetPage === 'course' && displayedCourse) selectCourse(displayedCourse, true);
  document.querySelector('main.content').scrollTop = scrollPos;
});
$('reader-back').addEventListener('click', () => {
  if (submittingWork) return;
  if (quizSession === readerHistory.at(-1) && quizSession) {
    const previous = readerHistory[0].returnPage;
    showPage(previous === 'reader' ? 'course' : previous);
    return;
  }
  if (readerDraft() && !window.confirm('Выйти без сохранения введённых данных?')) return;
  const reading = readerHistory.pop();
  if (reading) pausedDrafts.delete(reading);
  if (readerHistory.length) {
    const saved=pausedDrafts.get(readerHistory.at(-1));
    if (saved) paintReaderSnapshot(saved); else renderReader();
  } else {
    const backPage = !reading?.returnPage || reading.returnPage === 'reader'
      ? (displayedCourse ? 'course' : 'home') : reading.returnPage;
    showPage(backPage);
    if (backPage === 'course' && displayedCourse) {
      selectCourse(displayedCourse, true);
    }
    if (backPage === 'resources') {
      document.querySelector(`[data-section="${activeResource}"]`)?.classList.add('active');
      syncNavRoutes();
    }
    document.querySelector('main.content').scrollTop = reading?.returnScroll || 0;
  }
});
$('login-form').addEventListener('submit', async event => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector('button[type="submit"]');
  if (submit.disabled || forbidNewWork()) return;
  const status = $('login-status');
  const login = window.pywebview?.api?.login;
  if (!login) {
    status.textContent = 'Не удалось подключить интерфейс входа. Перезапустите приложение.';
    return;
  }
  const done = holdUpdate();
  submit.disabled = true;
  status.textContent = 'Подключаюсь к sdo.i-spo.ru';
  try {
    const result = await login($('username').value, $('password').value);
    if (!result.ok) {
      status.textContent = result.error || 'Не удалось войти';
      return;
    }
    await signedIn(result);
    status.textContent = '';
  } catch {
    status.textContent = 'Не удалось войти. Попробуйте ещё раз.';
    logAction('ui_error', 'login_failed');
  } finally {
    submit.disabled = false; done();
  }
});
$('logout').addEventListener('click', async () => {
  if (submittingWork) {showMessage('Дождитесь ответа СДО на отправку работы.');return;}
  if ((parkedQuiz || quizSession || pausedDrafts.size || readerDraft() || $('message-text').value)
      && !window.confirm('Выйти из аккаунта без сохранения незавершённой работы?')) return;
  // Logout is explicit. Never carry in-memory drafts into the next account.
  pausedDrafts.clear();
  readerHistory.length=0;
  quizSession = parkedQuiz = quickReturn = null;
  updateQuizBanner();
  await window.pywebview.api.logout();
  clearTimeout(cacheTimer);
  homeCacheOwner = ''; overallSnapshot = null; overallPhase = 'initial'; overallProgramsConfirmed = false;
  planPresentation.clear(); syncedTeachers.clear(); cachedConversations = []; teachersSyncComplete = false; clearQuizTimer(); pendingQuizFocus = null; resetStudyLane(); programsUnavailable=false; overallNoActive=false;
  ++progressRun; progressLoading = false; paintOverallProgress();
  cachedPrograms = [];
  cachedPanels = {};
  cachedProfile = null;
  dayCache.clear();
  chosenDocument = null;
  renderDocumentInfo();
  renderDocumentResults();
  $('document-progress-box').classList.add('hidden');
  $('document-status').textContent = '';
  updateDocumentButtons();
  ++resourceVersion;
  ++topicVersion;
  ++conversationListVersion;
  ++curriculumVersion;
  ++accountVersion;
  for (const map of [planRequests,planTimes,planFailures,courseFailures,dirtyProgress,planMeta,verifiedClicks]) map.clear();
  document.querySelector('.student-card-dialog[open]')?.close();
  ++progressVersion;
  ++planVersion;
  clearTimeout(progressDwell);
  clearInterval(progressRefresh);
  progressRows.clear();
  progressCache.clear();
  homePlanCache.clear();
  $('home-semester').replaceChildren();
  $('home-semester-badge').classList.add('hidden');
  sectionCache.clear();
  readerAssets.clear();
  readerAssetBytes = 0;
  pendingProgress.clear();
  ++dayVersion;
  selectedDayEvents = null;
  selectedDay = new Date();
  visibleMonth = new Date(selectedDay.getFullYear(), selectedDay.getMonth(), 1);
  $('nav-program').replaceChildren();
  $('nav-program-label').classList.add('hidden');
  showProgramName();
  $('client-caption').classList.add('hidden');
  programRequest = null;
  $('curriculum-program').replaceChildren();
  $('resource-program').replaceChildren();
  $('resource-content').replaceChildren();
  $('conversation-list').replaceChildren();
  $('conversation-messages').replaceChildren();
  $('message-text').value = '';
  $('people-search-input').value = '';
  $('back-to-conversations').classList.add('hidden');
  $('message-form').classList.add('hidden');
  $('conversation-title').textContent = 'Выберите переписку';
  currentConversation = null;
  messagesRead=notificationRead=null;publishedNotifications=false;pendingDayRefresh=null;pendingNotificationWrites.clear();
  messagesLoaded = false;
  curriculumLoaded = '';
  showPage('home');
  document.body.prepend(document.querySelector('.window-controls'));
  $('app').classList.add('hidden');
  $('login').classList.remove('hidden');
  $('username').value = '';
  $('password').value = '';
});
const keyDialog = $('key-dialog');
const quickKey = $('quick-key');
const keySteps = $('key-steps').cloneNode(true);
keySteps.removeAttribute('id');
keyDialog.querySelector('.key-guide').append(keySteps);
for (const link of document.querySelectorAll('.studio-link')) {
  link.onclick = async () => {
    const url = 'https://aistudio.google.com/apikey';
    try {
      if ((await window.pywebview.api.document_open_link(url)).ok) return;
    } catch {}
    link.textContent = url;
  };
}
quickKey.querySelector('button[type=button]').onclick = () => keyDialog.close();
keyDialog.addEventListener('close', () => { quickKey.reset(); keyDialog.report = null; });

async function requireGeminiKey(report) {
  const account = accountVersion;
  const state = await window.pywebview.api.study_ai_settings();
  if (account !== accountVersion) throw Error('Учётная запись изменилась.');
  if (state.profiles.some(p => p.mode === 'gemini' && p.id === state.active)) return;
  if (!keyDialog.open) {
    quickKey.querySelector('[role=status]').textContent = '';
    keyDialog.report = report;
    keyDialog.showModal();
  }
  throw Error('Подключите ключ Gemini и повторите действие.');
}

quickKey.onsubmit = async event => {
  event.preventDefault();
  const account = accountVersion;
  const submit = quickKey.querySelector('[type=submit]');
  const status = quickKey.querySelector('[role=status]');
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    const result = await window.pywebview.api.save_study_ai_settings(
      quickKey.elements.secret.value, quickKey.elements.profile.value);
    if (!result.ok) throw Error(result.error);
    if (account !== accountVersion || !keyDialog.open) return;
    keyDialog.close();
    $('quiz-toolbox').querySelector('select')?.dispatchEvent(new Event('refresh-ai-profiles'));
    loadAISettings().catch(() => {});
    const message = 'Ключ подключён. Нажмите кнопку ИИ ещё раз.';
    keyDialog.report?.(message);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
};

async function loadAISettings() {
  const config = await window.pywebview.api.study_ai_settings();
  paintAIProfiles($('ai-saved-profiles'), config.profiles, config.active);
  paintAIKeyLimits($('ai-key-limits'), config.profiles, config.active);
  $('ai-clear').disabled = !config.active;
  $('ai-clear-all').disabled = !config.profiles.length;
}
function paintAIKeyLimits(container, profiles, active) {
  if (!container) return;
  container.replaceChildren();
  if (!profiles.length) {
    container.classList.add('hidden');
    return;
  }
  container.classList.remove('hidden');
  for (const profile of profiles) {
    const info = profile.limits || {today: 0, minute: 0, status: 'ok', label: 'Доступен'};
    const row = element('div', 'ai-limit-row' + (profile.id === active ? ' is-active' : ''));
    const head = element('div', 'ai-limit-head');
    head.append(element('strong', '', profile.name + (profile.id === active ? ' · активный' : '')));
    const badge = element('span', 'ai-limit-badge', info.label || 'Доступен');
    badge.dataset.status = info.status || 'ok';
    head.append(badge);
    const meta = element('small', 'muted', `Сегодня: ${info.today || 0} запр. · За минуту: ${info.minute || 0}`);
    row.append(head, meta);
    container.append(row);
  }
  container.append(element('small', 'muted ai-limit-note',
    'Учёт запросов ведётся локально в ОСЭК (Google API не отдаёт точный остаток квоты). Дневной лимит сбрасывается в 00:00 PT (~10–11:00 МСК).'));
}
function paintAIProfiles(select, profiles, active) {
  const placeholder = element('option', '', profiles.length ? 'Выберите подключение' : 'Нет сохранённых ключей');
  placeholder.value = '';
  placeholder.disabled = true;
  select.replaceChildren(placeholder, ...profiles.map(profile => {
    const option = element('option', '', profile.name);
    option.value = profile.id;
    return option;
  }));
  select.value = profiles.some(profile => profile.id === active) ? active : '';
  select.disabled = !profiles.length;
}
async function changeAISettings(operation, success) {
  const status = $('ai-settings-status');
  try {
    const result = await operation();
    if (!result.ok) throw Error(result.error);
    status.textContent = success;
    await loadAISettings();
  } catch (error) {
    status.textContent = error.message;
  }
}
const manageAIProfiles = (action, success) => changeAISettings(() =>
  window.pywebview.api.manage_study_ai_keys(action, $('ai-saved-profiles').value), success);
$('ai-saved-profiles').addEventListener('change', () => manageAIProfiles('select', 'Ключ переключён.'));
$('ai-settings').addEventListener('submit', event => {
  event.preventDefault();
  changeAISettings(async () => {
    const result = await window.pywebview.api.save_study_ai_settings(
      $('ai-key').value, $('ai-name').value);
    if (result.ok) {
      $('ai-key').value = '';
      $('ai-name').value = '';
    }
    return result;
  }, 'Ключ добавлен.');
});
$('ai-clear').addEventListener('click', () => manageAIProfiles('remove', 'Ключ удалён.'));
$('ai-clear-all').addEventListener('click', () => {
  if (window.confirm('Удалить все сохранённые API-ключи для этой учётной записи?')) {
    manageAIProfiles('clear', 'Все ключи удалены.');
  }
});

function applyAppearance(theme) {
  const safe = [...$('theme-options').querySelectorAll('input[name=appearance]')].some(option => option.value === theme) ? theme : 'graphite';
  document.body.dataset.theme = safe;
  document.body.classList.toggle('light', safe === 'pearl');
  $('theme-options').querySelector('input[value="' + safe + '"]').checked = true;
}
let savedAppearance = 'graphite';
$('theme-options').addEventListener('change', async (event) => {
  const target = event.target;
  const panel = $('theme-options');
  const status = $('theme-status');
  const inputs = [...panel.querySelectorAll('input')];
  const choice = target.value;
  applyAppearance(choice);
  inputs.forEach(input => { input.disabled = true; });
  status.textContent = '';
  try {
    const result = await window.pywebview.api.set_appearance(choice);
    if (!result.ok) throw Error();
    savedAppearance = choice;
  } catch {
    applyAppearance(savedAppearance);
    status.textContent = 'Не удалось сохранить тему.';
  } finally {
    inputs.forEach(input => { input.disabled = false; });
  }
});
window.setWindowMaximized = maximized => {
  const button = $('window-maximize');
  const label = maximized ? 'Восстановить размер' : 'Развернуть';
  button.dataset.maximized = String(maximized);
  button.title = label;
  button.setAttribute('aria-label', label);
};
function windowCommand(command) {
  if (command==='close' && homeCacheOwner) {
    // The title-bar close does not outrun the last acknowledged plan/progress save.
    let timer;
    Promise.race([flushHomeCache(),new Promise(resolve=>{timer=setTimeout(resolve,1500);})])
      .finally(()=>{clearTimeout(timer);window.pywebview?.api?.window_command(command);}); return;
  }
  window.pywebview?.api?.window_command(command);
}
for (const [id, command] of [['window-minimize', 'minimize'], ['window-maximize', 'toggle_maximize'], ['window-close', 'close']]) {
  $(id).addEventListener('click', () => windowCommand(command));
}
for (const region of document.querySelectorAll('.login-drag, .app-header')) {
  region.addEventListener('mousedown', event => {
    if (nativeDrag && event.button === 0 &&
        !event.target.closest('button, summary, a, input, select, textarea, .nav-popover')) windowCommand('drag');
  });
  region.addEventListener('dblclick', event => {
    if (!event.target.closest('button, summary, a, input, select, textarea, .nav-popover')) {
      windowCommand('toggle_maximize');
    }
  });
}
window.addEventListener('pywebviewready', init);
window.addEventListener('error', event => logAction('ui_error', 'script:' + (event.lineno || 0) + ':' + (event.colno || 0)));
window.addEventListener('unhandledrejection', () => logAction('ui_error', 'promise_rejected'));
document.addEventListener('click', event => { const button = event.target.closest('button'); if (button?.id) logAction('button', button.id); });

let messagesRead=null,notificationRead=null,publishedNotifications=false;
async function loadConversations() {
  if(messagesRead && messagesRead.version===conversationListVersion) return messagesRead.task;
  const version = ++conversationListVersion, account=accountVersion,unlock=holdStandardRead();
  $('back-to-conversations').classList.add('hidden');
  if (!messagesLoaded) empty($('conversation-list'), 'Загружаю переписки…');
  const task=(async()=>{
    try {
      const result=await Promise.resolve().then(()=>window.pywebview.api.conversations());
      if(account!==accountVersion || version!==conversationListVersion) return;
      if(!result.ok) throw Error(result.error);
      paintConversations(result.items);revealContent($('conversation-list'));
    } catch (error) {
      if(account===accountVersion && version===conversationListVersion && !messagesLoaded) empty($('conversation-list'),error.message);
    } finally {if(messagesRead?.version===version) messagesRead=null;unlock();}
  })();
  messagesRead={version,task};return task;
}
async function refreshNotificationPage() {
  if(notificationRead) return notificationRead;
  const account=accountVersion,epoch=notificationWriteEpoch,unlock=holdStandardRead();
  const task=Promise.resolve().then(()=>window.pywebview.api.dashboard_panel('notifications')).then(result=>{
    if(account===accountVersion && epoch===notificationWriteEpoch && !pendingNotificationWrites.size && result?.ok) applyNotifications(result.data.notifications,result.data.unread_notifications);
  }).finally(()=>{if(notificationRead===task) notificationRead=null;unlock();});
  notificationRead=task;return task;
}
function applyNotifications(items,unread) {
  if(!Array.isArray(items)) return;
  publishedNotifications=true;
  model.unread_notifications=unread ?? model.unread_notifications;renderNotificationCount();
  if (JSON.stringify(model.notifications)===JSON.stringify(items)) return;
  const list=$('notifications-list');
  const opened=new Set((model.notifications || []).filter((item,i)=>list.children[i]?.open).map(item=>item.id));
  model.notifications=items;renderItems(list,items,'notification');
  items.forEach((item,i)=>{if(item.id && opened.has(item.id)){
    list.children[i].dataset.restored='1';list.children[i].open=true;
  }});
}

window.refreshInbox = (owner, kind, data) => {
  if (!homeCacheOwner || owner !== homeCacheOwner) return;
  if (kind==='calendar' && Array.isArray(data?.events)) {
    const key=dayKey(selectedDay),was=model.events || [];
    const dayItems=items=>items.filter(e=>eventDay(e)===key);
    cachedPanels.calendar={events:data.events};model.events=data.events;scheduleHomeCache();
    if(JSON.stringify(was)===JSON.stringify(data.events)) return;
    renderMiniCalendar();
    // Refresh detail only if this particular displayed day actually changed; never launch a sweep
    // of all dates or fetch again merely because the same snapshot was pushed.
    if(JSON.stringify(dayItems(was))!==JSON.stringify(dayItems(data.events))) {
      // Keep the last actual day detail until its replacement arrives, even across a parked exam.
      pendingDayRefresh={key,account:accountVersion};refreshPendingDay();
    }
  } else if (kind==='messages') {
    if(Array.isArray(data) && !messagesRead && $('back-to-conversations').classList.contains('hidden')) paintConversations(data);
  } else if(kind==='notifications' && !notificationRead && !pendingNotificationWrites.size) applyNotifications(data?.items,data?.unread);
};

function safeAvatarUrl(raw) {
  if (typeof raw !== 'string' || !raw || raw.length > 512) return '';
  try {
    const u = new URL(raw);
    if (u.origin !== 'https://sdo.i-spo.ru' || u.username || u.password || u.hash) return '';
    if (!u.pathname.startsWith('/pluginfile.php/') && !u.pathname.startsWith('/theme/')) return '';
    if (![...u.searchParams].every(([k, v]) => k === 'rev' && /^\d{1,16}$/.test(v))) return '';
    return raw;
  } catch { return ''; }
}

function personInitials(name) {
  const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return '?';
  return parts.slice(0, 2).map(word => Array.from(word)[0].toUpperCase()).join('');
}

function personAvatar(url, name, sizeClass = '') {
  const wrap = element('span', 'message-avatar' + (sizeClass ? ' ' + sizeClass : ''));
  wrap.setAttribute('aria-hidden', 'true');
  wrap.append(element('span', 'message-avatar-initials', personInitials(name)));
  const safe = safeAvatarUrl(url);
  if (safe) {
    const img = element('img', 'message-avatar-img');
    img.alt = '';
    img.dataset.sdoImage = safe;
    imageObserver.observe(img);
    wrap.append(img);
  }
  return wrap;
}

function setConversationHeader(name, avatar = '') {
  const heading = $('conversation-title');
  heading.replaceChildren(personAvatar(avatar, name, 'message-avatar-lg'), element('span', '', name));
}

function syncCurriculumTeachers() {
  const allowedIds = overallProgramIds();
  if (!allowedIds.length) return;
  const allComplete = overallProgramsConfirmed && allowedIds.every(pid => {
    const meta = planMeta.get(pid);
    return meta?.complete === true && !meta.stale;
  });
  const found = new Map();
  for (const pid of allowedIds) {
    const live = homePlanCache.get(pid);
    const meta = planMeta.get(pid);
    const rows = Array.isArray(live) && !meta?.stale ? disciplineRows(live) : (planPresentation.get(pid)?.rows || []);
    for (const row of rows) {
      if (row.stale || !row.teacher) continue;
      const tid = String(row.teacherId || teacherProfileId(row.teacher_url) || '');
      if (!/^[1-9]\d{0,15}$/.test(tid)) continue;
      const rawUrl = row.teacher_url || row.teacherUrl || ('https://sdo.i-spo.ru/user/profile.php?id=' + tid);
      if (!safeBookmark(rawUrl, 'teacher', tid)) continue;
      const name = safeSavedText(row.teacher, 160);
      if (!name) continue;
      const existing = found.get(tid) || {userId: tid, name, profileUrl: rawUrl, subjects: [], programs: []};
      existing.name = name;
      existing.profileUrl = rawUrl;
      const rowAvatar = safeAvatarUrl(row.teacher_avatar || row.avatar);
      if (rowAvatar) existing.avatar = rowAvatar;
      else if (syncedTeachers.get(tid)?.avatar && !existing.avatar) existing.avatar = syncedTeachers.get(tid).avatar;
      if (!existing.programs.includes(pid)) existing.programs.push(pid);
      const subject = safeSavedText(row.title, 200);
      if (subject && !existing.subjects.includes(subject) && existing.subjects.length < 30) existing.subjects.push(subject);
      found.set(tid, existing);
    }
  }
  let changed = false;
  for (const [tid, item] of found) {
    const prev = syncedTeachers.get(tid);
    if (!prev || JSON.stringify(prev) !== JSON.stringify(item)) {
      syncedTeachers.set(tid, item);
      changed = true;
    }
  }
  if (allComplete) {
    for (const tid of [...syncedTeachers.keys()]) {
      if (!found.has(tid)) {
        syncedTeachers.delete(tid);
        changed = true;
      }
    }
    if (!teachersSyncComplete) {
      teachersSyncComplete = true;
      changed = true;
    }
  }
  if (changed) {
    scheduleHomeCache();
    if (!$('page-messages').classList.contains('hidden') && $('back-to-conversations').classList.contains('hidden') && messagesLoaded) {
      paintConversations(cachedConversations);
    }
  }
}

async function ensureTeachersSynced() {
  const account = accountVersion;
  try {
    if (!cachedPrograms.length && await renderHomePrograms() === false) return;
    if (account !== accountVersion) return;
    for (const program of cachedPrograms) {
      if (account !== accountVersion || $('page-messages').classList.contains('hidden')) return;
      if (backgroundPaused()) { retryLearningWhenIdle(account); return; }
      const pid = String(program.id);
      if (homePlanCache.has(pid) && Date.now() - (planTimes.get(pid) || 0) < progressFreshMs) continue;
      try { await requestProgramPlan(pid); }
      catch (error) { if (error instanceof DeferredStudyRead) return; }
    }
    if (account === accountVersion) syncCurriculumTeachers();
  } catch {}
}

async function openTeacherConversation(teacher) {
  const account = accountVersion;
  const placeholder = {userId: Number(teacher.userId), name: teacher.name, avatar: teacher.avatar || '', id: null, pendingTeacher: true};
  currentConversation = placeholder;
  logAction('message_open');
  setConversationHeader(teacher.name, teacher.avatar);
  $('message-form').classList.add('hidden');
  empty($('conversation-messages'), 'Проверяю доступность переписки…');
  try {
    const result = await window.pywebview.api.student_section('teacher', '', teacher.profileUrl, true);
    if (account !== accountVersion || currentConversation !== placeholder) return;
    if (!result?.ok || !result.data?.contact) {
      empty($('conversation-messages'), result?.error || 'Не удалось открыть диалог с преподавателем.');
      return;
    }
    await openConversation(result.data.contact);
  } catch {
    if (account === accountVersion && currentConversation === placeholder) {
      empty($('conversation-messages'), 'Не удалось открыть диалог с преподавателем.');
    }
  }
}

function paintConversations(items) {
  messagesLoaded = true;
  cachedConversations = Array.isArray(items) ? items : [];
  const list = $('conversation-list'); list.replaceChildren();
  const seenIds = new Set();
  const seenNames = new Set();
  for (const item of cachedConversations) {
    if (item.userId) seenIds.add(String(item.userId));
    if (item.name) seenNames.add(String(item.name).trim().toLowerCase());
    const row = element('button', 'conversation-row');
    row.type = 'button';
    row.dataset.conversationId = item.id;
    const body = element('div', 'conversation-row-body');
    body.append(element('strong', 'conversation-row-name', item.name));
    if (item.unread) body.append(element('span', 'unread-pill', `${item.unread} новых`));
    row.append(personAvatar(item.avatar, item.name), body);
    row.addEventListener('click', () => openConversation(item));
    list.append(row);
  }
  const teachers = [...syncedTeachers.values()]
    .filter(t => !seenIds.has(String(t.userId)) && !seenNames.has(t.name.trim().toLowerCase()))
    .sort((a, b) => a.name.localeCompare(b.name, 'ru'));
  if (teachers.length) {
    list.append(element('p', 'muted conversation-group-label', 'Преподаватели'));
    for (const teacher of teachers) {
      const row = element('button', 'conversation-row teacher-contact-row');
      row.type = 'button';
      row.dataset.teacherId = teacher.userId;
      const body = element('div', 'conversation-row-body');
      body.append(element('strong', 'conversation-row-name', teacher.name));
      if (teacher.subjects?.length) {
        const preview = teacher.subjects.slice(0, 2).join(', ') + (teacher.subjects.length > 2 ? ` +${teacher.subjects.length - 2}` : '');
        body.append(element('small', 'muted', preview));
      }
      row.append(personAvatar(teacher.avatar, teacher.name), body);
      row.addEventListener('click', () => openTeacherConversation(teacher));
      list.append(row);
    }
  }
  if (!cachedConversations.length && !teachers.length) empty(list, 'Переписок пока нет.');
}

function buildSearchResultRow(person) {
  const teacher = person.userId ? syncedTeachers.get(String(person.userId)) : null;
  const closed = person.canMessage === false;
  const row = element('button', 'conversation-row person-result-row' + (closed ? ' person-closed' : ''));
  row.type = 'button';
  const body = element('div', 'person-result-body');
  body.append(element('strong', 'person-result-name', person.name));
  const meta = element('div', 'person-result-meta');
  if (teacher) meta.append(element('span', 'person-pill person-pill-teacher', 'Преподаватель'));
  if (person.isContact) meta.append(element('span', 'person-pill', 'В контактах'));
  if (person.id) meta.append(element('span', 'person-pill person-pill-active', 'Есть диалог'));
  if (closed) meta.append(element('span', 'person-pill person-pill-closed', 'Сообщения закрыты'));
  else if (!teacher && !person.isContact && !person.id) meta.append(element('span', 'muted', 'Можно написать'));
  body.append(meta);
  if (teacher?.subjects?.length) {
    const preview = teacher.subjects.slice(0, 2).join(', ') + (teacher.subjects.length > 2 ? ` +${teacher.subjects.length - 2}` : '');
    body.append(element('small', 'muted', preview));
  }
  row.append(personAvatar(person.avatar || teacher?.avatar, person.name), body);
  row.addEventListener('click', () => openConversation({...person, avatar: person.avatar || teacher?.avatar || ''}));
  return row;
}

$('people-search-form').addEventListener('submit', async event => {
  event.preventDefault();
  const version = ++conversationListVersion;
  const list = $('conversation-list');
  $('back-to-conversations').classList.remove('hidden');
  empty(list, 'Ищу собеседников…');
  const result = await window.pywebview.api.search_people($('people-search-input').value);
  if (version !== conversationListVersion) return;
  if (!result.ok) {
    empty(list, result.error);
    return;
  }
  list.replaceChildren();
  const people = Array.isArray(result.data) ? result.data : [];
  if (!people.length) { empty(list, 'СДО не нашла собеседников.'); return; }
  list.append(element('p', 'muted search-results-meta', `Найдено: ${people.length}`));
  const isKnown = person => Boolean(person.isContact || person.id || (person.userId && syncedTeachers.has(String(person.userId))));
  const known = people.filter(isKnown);
  const others = people.filter(person => !isKnown(person));
  if (known.length && others.length) {
    list.append(element('p', 'muted conversation-group-label', 'Контакты и преподаватели'));
    for (const person of known) list.append(buildSearchResultRow(person));
    list.append(element('p', 'muted conversation-group-label', 'Пользователи СДО'));
    for (const person of others) list.append(buildSearchResultRow(person));
  } else {
    for (const person of people) list.append(buildSearchResultRow(person));
  }
});
$('back-to-conversations').addEventListener('click', () => {
  $('people-search-input').value = '';
  loadConversations();
});

async function openConversation(item) {
  currentConversation = item;
  logAction('message_open');
  setConversationHeader(item.name, item.avatar);
  $('message-form').classList.add('hidden');
  if (!item.id) {
    empty($('conversation-messages'), item.canMessage ? 'Новая переписка' : 'СДО запретила отправку сообщений этому собеседнику.');
    $('message-form').classList.toggle('hidden', !item.canMessage);
    return;
  }
  empty($('conversation-messages'), 'Загружаю сообщения…');
  const result = await window.pywebview.api.conversation_messages(item.id);
  if (currentConversation !== item) return;
  if (!result.ok) { empty($('conversation-messages'), result.error); return; }
  const box = $('conversation-messages'); box.replaceChildren();
  for (const message of result.items) {
    box.append(element('div', 'message-bubble' + (message.mine ? ' own' : ''), message.text));
  }
  if (!result.items.length) empty(box, 'Сообщений пока нет.');
  $('message-form').classList.remove('hidden');
  box.scrollTop = box.scrollHeight;
  animateIn(box);
  const account = accountVersion;
  try {
    const marked = await window.pywebview.api.mark_conversation_read(item.id);
    if (account !== accountVersion) return;
    if (!marked.ok) throw Error(marked.error);
    item.unread = 0;
    const row = [...$('conversation-list').children].find(node => node.dataset.conversationId === String(item.id));
    if (row) row.querySelector('.unread-pill')?.remove();
  } catch (error) {
    if (account === accountVersion && currentConversation === item) showMessage(error.message || 'Не удалось отметить переписку прочитанной');
  }
}
$('message-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!currentConversation || $('message-form').querySelector('button').disabled) return;
  const original = $('message-text').value;
  const text = $('message-text').value.trim();
  if (!text) return;
  const conversation = currentConversation;
  const done = holdUpdate();
  $('message-form').querySelector('button').disabled = true;
  let result;
  try {
    result = conversation.id
      ? await window.pywebview.api.send_message(conversation.id, text)
      : await window.pywebview.api.send_to_user(conversation.userId, text);
  } catch {
    showMessage('Не удалось подтвердить отправку. Черновик сохранён в поле.'); return;
  } finally {
    $('message-form').querySelector('button').disabled = false; done();
  }
  logAction('message_send', result.ok ? 'success' : 'failed');
  if (!result.ok) { showMessage(result.error); return; }
  if (currentConversation !== conversation) return;
  if ($('message-text').value === original) $('message-text').value = '';
  queueUpdateSync();
  if (conversation.id) {
    await openConversation(conversation);
  } else {
    empty($('conversation-messages'), 'СДО подтвердила отправку. Новая беседа появится в списке переписок.');
    await loadConversations();
  }
});

const externalDocumentServices = [
  ['Plagiat.AI', 'Проверка на заимствования и признаки ИИ. Загрузите документ на сайте вручную.', 'https://plagiat.ai/'],
  ['Анти-Плагио', 'Проверка вставленного текста или файла TXT / DOCX. Документ отправляется только на сайте.', 'https://anti-plagio.ru/'],
];

const documentGroups = {
  general: {
    indexes: [['plumb', 'Plumb Search', 'Публичный индекс сайтов · точные и похожие совпадения.'],
      ['cyberleninka', 'КиберЛенинка', 'Русские научные статьи · поиск по названиям и аннотациям.'],
      ['wiki', 'Википедия', 'Русская или английская Википедия · текст найденных страниц.']],
    services: [...externalDocumentServices, ['Text.ru', 'Бесплатная проверка текста с лимитами.', 'https://text.ru/antiplagiat'],
      ['Advego Plagiatus', 'Бесплатная онлайн-проверка текста; есть отдельная программа.', 'https://advego.com/antiplagiat/'],
      ['eTXT', 'Есть бесплатная онлайн-проверка с ограничениями.', 'https://www.etxt.ru/antiplagiat/'],
      ['Content Watch', 'Бесплатная проверка текста без регистрации, с дневным лимитом.', 'https://content-watch.ru/text/'],
      ['DupliChecker', 'Есть бесплатная проверка текста или файла с лимитом.', 'https://www.duplichecker.com/']],
  },
  academic: {
    indexes: [['cyberleninka', 'КиберЛенинка', 'Русские научные статьи · поиск по названиям и аннотациям.'],
      ['openalex', 'OpenAlex', 'Открытая база научных публикаций · русские и зарубежные статьи.'],
      ['doaj', 'DOAJ', 'Открытые научные журналы · совпадения в аннотациях.'],
      ['wiki', 'Википедия', 'Справочные материалы · текст найденных страниц.']],
    services: [...externalDocumentServices, ['Антиплагиат.ру', 'Тариф «Бесплатный»: открытый интернет и краткий отчёт. Требуется аккаунт.', 'https://antiplagiat.ru/'],
      ['АП ВУЗ', 'Проверка уникальности и признаков ИИ с подробным отчётом. Документ загружается на сайте вручную.', 'https://ap-vuz.ru/'],
      ['Quetext', 'Бесплатный тариф для коротких текстов. Подходит для проверки фрагмента работы.', 'https://www.quetext.com/'],
      ['Руконтекст', 'Проверка через учебное заведение по билету преподавателя. Самостоятельная проверка платная.', 'https://text.rucont.ru/']],
  },
};
let chosenDocument = null;
let documentBusy = false;
const documentSize = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 1});
const selectedDocumentGroup = () => $('document-groups').querySelector('input:checked').value;

function checkLink(label, url, className='internal-link') {
  const button = element('button', className, label);
  button.type = 'button';
  button.addEventListener('click', async () => {
    try {
      const result = await window.pywebview.api.document_open_link(url);
      if (!result.ok) throw Error();
    } catch { showMessage('Не удалось открыть ссылку в браузере.'); }
  });
  return button;
}

function renderDocumentResults(results = [], running = false) {
  const list = $('document-checkers');
  const {indexes, services} = documentGroups[selectedDocumentGroup()];
  list.replaceChildren();
  const checkedMax = Math.max(0, ...results.map(row => row.checked || 0));
  if (checkedMax > 0) {
    const matchedPhrases = new Set();
    let exactCount = 0;
    let similarCount = 0;
    for (const row of results) {
      for (const match of row.matches || []) {
        const key = `${match.page || ''}|${match.text}`;
        if (!matchedPhrases.has(key)) {
          matchedPhrases.add(key);
          if (match.kind === 'similar') similarCount++;
          else exactCount++;
        }
      }
    }
    const originality = Math.max(0, Math.round(100 * (checkedMax - matchedPhrases.size) / checkedMax));
    const summaryPanel = element('div', 'panel document-checker');
    summaryPanel.append(
      element('strong', '', `Оценка по открытым источникам: ${originality}% оригинальности`),
      element('p', 'muted document-note', matchedPhrases.size
        ? `Найдены совпадения в ${matchedPhrases.size} из ${checkedMax} проверенных фраз (точных: ${exactCount}, похожих: ${similarCount}).`
        : `В ${checkedMax} проверенных фразах совпадений не найдено.`)
    );
    list.append(summaryPanel);
  }
  for (const [id, name, help] of indexes) {
    const item = element('details', 'panel document-checker');
    const result = results.find(row => row.id === id);
    const count = result?.matches.length || 0;
    const status = result?.checked ? `Совпадения: ${count} из ${result.checked}`
      : result?.error || (running ? 'Ищу…' : 'Готов к проверке');
    const summary = element('summary', 'document-check-summary');
    summary.append(element('strong', '', name), element('span', 'document-badge', status));
    item.append(summary, element('p', 'muted document-note', help));
    if (result?.checked) {
      const meter = element('progress', 'document-meter');
      meter.max = result.checked;
      meter.value = count;
      meter.setAttribute('aria-label', `Фраз с совпадениями: ${count} из ${result.checked}`);
      item.append(meter);
      item.append(element('p', 'muted document-note', `Проверено фраз: ${result.checked} из ${result.sampled}.`));
    }
    if (result?.error && result.checked) item.append(element('p', 'muted document-note', result.error + '. Показаны частичные результаты.'));
    for (const match of result?.matches || []) {
      const row = element('div', 'document-match');
      const kindLabel = match.kind === 'similar' ? ` · Похожее (${match.score}%)` : ' · Точное';
      row.append(element('blockquote', '', (match.page ? `Стр. ${match.page} · ` : '') + match.text + kindLabel));
      for (const source of match.sources) row.append(checkLink(source.title, source.url));
      item.append(row);
    }
    item.open = Boolean(count);
    list.append(item);
  }
  const links = $('document-services');
  links.replaceChildren();
  for (const [name, help, url, action = 'Открыть в браузере ↗'] of services) {
    const card = element('article', 'document-service');
    card.append(element('strong', '', name), element('small', 'muted', help), checkLink(action, url, 'ghost'));
    links.append(card);
  }
}

function updateDocumentButtons() {
  $('document-pick').disabled = documentBusy;
  $('document-groups').disabled = documentBusy;
  $('document-run').disabled = documentBusy || !chosenDocument;
}

function renderDocumentInfo() {
  const details = $('document-info');
  details.replaceChildren();
  details.classList.toggle('hidden', !chosenDocument);
  if (!chosenDocument) return;
  const bytes = chosenDocument.size;
  const size = bytes < 1024 ? documentSize.format(bytes) + ' Б'
    : bytes < 1024 * 1024 ? documentSize.format(bytes / 1024) + ' КБ'
      : documentSize.format(bytes / (1024 * 1024)) + ' МБ';
  for (const [label, value] of [['Файл', chosenDocument.name], ['Размер', size], ['Путь', chosenDocument.path]]) {
    details.append(element('dt', 'muted', label), element('dd', '', value));
  }
}

async function chooseDocument() {
  if (documentBusy || forbidNewWork()) return;
  const account = accountVersion;
  documentBusy = true;
  updateDocumentButtons();
  const status = $('document-status');
  status.textContent = 'Читаю выбранный файл…';
  try {
    const result = await window.pywebview.api.document_pick();
    if (account !== accountVersion) return;
    if (!result.ok) throw Error(result.error);
    status.textContent = '';
    if (result.cancelled) return;
    chosenDocument = result.file;
    renderDocumentInfo();
    renderDocumentResults();
    $('document-progress-box').classList.add('hidden');
  } catch (error) {
    if (account === accountVersion) status.textContent = chosenDocument ? `${error.message} Предыдущий файл остаётся выбранным.` : error.message;
  } finally {
    documentBusy = false;
    updateDocumentButtons();
  }
}

function paintDocumentProgress(percent, label = `${percent}%`) {
  $('document-progress').value = percent;
  $('document-count').textContent = label;
}

$('document-groups').addEventListener('change', () => {
  $('document-status').textContent = '';
  $('document-progress-box').classList.add('hidden');
  renderDocumentResults();
  updateDocumentButtons();
});
$('document-pick').addEventListener('click', chooseDocument);
async function runDocumentCheck() {
  if (documentBusy || !chosenDocument || forbidNewWork()) return;
  const account = accountVersion;
  documentBusy = true;
  updateDocumentButtons();
  const status = $('document-status');
  status.textContent = '';
  renderDocumentResults([], true);
  $('document-progress-box').classList.remove('hidden');
  paintDocumentProgress(0);
  const api = window.pywebview.api;
  let finished = false;
  let pollBusy = false;
  const timer = setInterval(async () => {
    if (pollBusy) return;
    pollBusy = true;
    try {
      const state = await api.document_check_progress();
      if (!finished && account === accountVersion && state.total) paintDocumentProgress(Math.floor(100 * state.completed / state.total));
    } catch { clearInterval(timer); }
    finally { pollBusy = false; }
  }, 260);
  try {
    const result = await api.document_check(selectedDocumentGroup());
    if (account !== accountVersion) return;
    if (!result.ok) throw Error(result.error);
    renderDocumentResults(result.results);
    const checked = result.results.some(source => source.checked);
    const partial = result.results.some(source => source.error);
    paintDocumentProgress(100, checked ? (partial ? 'Завершён с ограничениями' : 'Готово · 100%') : 'Нет результатов');
  } catch (error) {
    if (account === accountVersion) {
      renderDocumentResults();
      paintDocumentProgress(0, 'Прервано');
      status.textContent = error.message;
    }
  } finally {
    finished = true;
    clearInterval(timer);
    documentBusy = false;
    updateDocumentButtons();
  }
}
$('document-run').addEventListener('click', runDocumentCheck);
renderDocumentResults();
updateDocumentButtons();
