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
let notificationReads = Promise.resolve();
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
let cacheTimer;
function scheduleHomeCache() {
  if (!homeCacheOwner) return;
  clearTimeout(cacheTimer);
  cacheTimer = setTimeout(() => {
    window.pywebview.api.save_home_cache?.(homeCacheOwner, {
      programs: cachedPrograms, plans: [...homePlanCache].slice(-20),
      progress: [...progressCache].slice(-100), days: [...dayCache].slice(-28), panels: cachedPanels,
      profile: cachedProfile, dashboard: {courses: model.courses, profile: model.profile},
    }).catch(() => {});
  }, 250);
}

const homePlanCache = new Map();
const sectionCache = new Map();
const pendingProgress = new Set();
let progressLoading = false;
let dayVersion = 0;
let selectedDay = new Date();
let visibleMonth = new Date(selectedDay.getFullYear(), selectedDay.getMonth(), 1);
let selectedDayEvents = null;
const monthFormat = new Intl.DateTimeFormat('ru-RU', {month: 'long', year: 'numeric'});
const dayFormat = new Intl.DateTimeFormat('ru-RU', {dateStyle: 'full'});
const navGroups = [...document.querySelectorAll('.nav-group')];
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
      item.marking = false;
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
  if (!programRequest) programRequest = window.pywebview.api.programs();
  const result = await programRequest;
  if (!result.ok) {
    programRequest = null;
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
let submittingQuiz = false;
let quickReturn = null;

function updateQuizBanner() {
  $('return-to-quiz').classList.toggle('hidden', !parkedQuiz);
}

function readerSnapshot() {
  return {history: readerHistory.slice(), scroll: document.querySelector('main.content').scrollTop,
    title: $('reader-title').textContent, status: $('reader-status').textContent,
    reference: courseReference, body: [...$('reader-content').childNodes]};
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
  readerHistory.splice(0, readerHistory.length, ...state.history);
  showPage('reader');
  $('reader-title').textContent = state.title;
  $('reader-status').textContent = state.status;
  syncQuizResultsNavigation(state.history.at(-1));
  $('reader-content').replaceChildren(...state.body);
  syncCourseReference(state.reference);
  mountQuizPanels();
  syncQuestionAIButtons();
  $('quiz-toolbox').querySelector('.study-ai-account select')?.dispatchEvent(new Event('refresh-ai-profiles'));
  document.querySelector('main.content').scrollTop = state.scroll;
}

$('return-to-quiz').addEventListener('click', restoreQuiz);

function showPage(page, program = '') {
  closeNavigation();
  if (page !== 'resources') ++resourceVersion;
  logAction('tab', page);
  if (homeCacheOwner && !$('page-' + page)?.matches('.page:not(.hidden)')) playInterfaceSound('navigation');
  if (!['resources', 'reader', 'course'].includes(page)) sessionStorage.setItem('osek-page', page);
  if (page !== 'reader') {
    if (quizSession) parkQuiz();
    readerHistory.length = 0;
    ++readerVersion;
    $('reader-content').replaceChildren();
    syncCourseReference(null);
  }
  document.querySelectorAll('.page').forEach(node => node.classList.toggle('hidden', node.id !== 'page-' + page));
  document.querySelectorAll('.nav').forEach(node => node.classList.toggle('active', node.dataset.page === page || page === 'course' && node.dataset.page === 'courses'));
  document.querySelector('main.content').scrollTop = 0;
  if (page === 'home') queueProgress();
  if (page === 'curriculum') loadCurriculum(program || $('nav-program').value);
  if (page === 'messages' && !messagesLoaded) loadConversations();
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
    const result = await window.pywebview.api.course_image(url);
    if (!result.ok) throw Error(result.error);
    if (account !== accountVersion) return;
    if (url.includes('/mod_gbooks/pages/')) rememberReaderAsset(url, result.data, result.data.length);
    if (image.isConnected) image.src = result.data;
  } catch (error) {
    if (!image.isConnected) return;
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
      : await api.student_section(section, needsProgram ? selector.value : '', url);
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
  }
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
  function finishSection() {
    if (!section.firstChild) return;
    const reader = readerHistory.at(-1);
    const testOpen = reader && new URL(reader.originalUrl || reader.url).pathname.startsWith('/mod/quiz/');
    if (topics.length && testOpen) {
      const actions = element('div', 'reference-module-actions');
      section.querySelector('.reference-topic').before(actions);
      const sectionKey = JSON.stringify(topics.map(topic => topic.url));
      const sectionTopics = topics;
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
          return await generateSectionSummaries(sectionTopics, updateStatus);
        } finally {
          pendingReferenceSections.delete(sectionKey);
          content.querySelectorAll('[data-summary-section]').forEach(syncReferenceSection);
        }
      }, markReady);
      const account = accountVersion;
      window.pywebview.api.study_pdf_topics(sectionTopics, 'cached').then(result => {
        if (account === accountVersion && section.isConnected && result.ok) {
          markReady(result.data.filter(item => item.markdown).length === sectionTopics.length);
        }
      }).catch(() => {});
      syncReferenceSection(section);
    }
    content.append(section);
  }
  for (const item of courseReference.topics) {
    if (item.kind === 'раздел') {
      finishSection();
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
  finishSection();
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
  if (!missing.length && !saved.size) return {ok: false, error: lookupError || 'В разделе нет доступного текста или PDF.'};
  let generated = {ok: true, data: []};
  if (missing.length) {
    generated = await withElapsedTime(updateStatus, 'Gemini готовит конспект',
      () => api.study_pdf_topics(missing, 'generate'));
  }
  if (!generated.ok) return generated;
  if (generated.data.some(item => item.markdown)) playInterfaceSound('ready');
  const count = saved.size + generated.data.filter(item => item.markdown).length;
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
    const result = await api.save_study_summary_pdf(topic.title, topic.url);
    if (!result.ok) status.textContent = result.error;
    else if (result.saved) status.textContent = 'PDF-конспект сохранён.';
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
  if (!courseReference) return;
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
    const result = section === 'pdf' ? {ok: true, data: {}} : await api.student_section('material', '', url);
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

function openReader(section, title, url, avatar = '', reference = null) {
  if (parkedQuiz && section === 'material' && new URL(url).pathname.startsWith('/mod/quiz/')) { restoreQuiz(); return; }
  if (submittingQuiz) return;
  if (quizSession && readerHistory.at(-1) === quizSession) {
    const path = section === 'material' ? new URL(url).pathname : '';
    if (path !== '/mod/quiz/summary.php') { parkQuiz(); readerHistory.length = 0; }
  }
  const current = document.querySelector('.page:not(.hidden)');
  const previous = readerHistory.at(-1);
  if (previous) previous.scroll = document.querySelector('main.content').scrollTop;
  readerHistory.push({
    section, title, url, originalUrl: url, avatar, reference: reference || previous?.reference || null,
    returnPage: current.id.slice(5),
    returnScroll: document.querySelector('main.content').scrollTop,
    scroll: 0, pdfIndex: 0,
  });
  renderReader();
}

async function renderReader() {
  const reading = readerHistory.at(-1);
  const version = ++readerVersion;
  showPage('reader');
  syncCourseReference(reading.reference);
  syncQuizResultsNavigation(null);
  const content = $('reader-content');
  content.replaceChildren();
  mountQuizPanels();
  $('reader-title').textContent = reading.title;
  $('reader-status').textContent = serverLoading;
  try {
    const api = window.pywebview.api;
    const result = reading.section === 'pdf'
      ? await savedPdfPage(reading.url, reading.pdfIndex)
      : await api.student_section(reading.section, '', reading.url, reading.section === 'material');
    if (version !== readerVersion) return;
    if (!result.ok) throw Error(result.error);
    if (reading.section === 'pdf') renderPdf(result.data, reading);
    else paintReader(result.data, reading);
    if (!reading.scroll && !content.querySelector('.activity-question')) revealContent(content);
    if (reading.section === 'pdf') $('reader-status').textContent = '';
    document.querySelector('main.content').scrollTop = reading.scroll;
  } catch (error) {
    if (version === readerVersion) $('reader-status').textContent = error.message;
  }
}

function paintReader(data, reading) {
  const content = $('reader-content');
  content.replaceChildren();
  $('reader-status').textContent = data.notice || '';
  if (data.title) $('reader-title').textContent = data.title;
  if (data.url) reading.url = data.url;
  reading.quizReviewUrl = data.quizReviewUrl;
  syncQuizResultsNavigation(reading);
  const path = reading.section === 'material' ? new URL(reading.url).pathname : '';
  if (['/mod/quiz/attempt.php', '/mod/quiz/summary.php'].includes(path)) quizSession = reading;
  else if (quizSession === reading || path === '/mod/quiz/review.php') quizSession = null;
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
}

function syncQuizResultsNavigation(reading) {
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
      send.disabled = true;
      try {
        const api = window.pywebview.api;
        const result = contact.id ? await api.send_message(contact.id, field.value) : await api.send_to_user(contact.userId, field.value);
        if (!result.ok) throw Error(result.error);
        field.value = '';
        status.textContent = 'СДО подтвердила отправку.';
      } catch (error) {
        status.textContent = error.message;
      } finally {
        send.disabled = false;
      }
    });
  }
  parent.append(form);
}

function curriculumTeacher(item) {
  if (!item.teacher_url) return element('span', '', item.teacher);
  return internalLink(item.teacher, () => openReader('teacher', item.teacher, item.teacher_url, item.teacher_avatar));
}

let questionAIPending = false;

function syncQuestionAIButtons(buttons = document.querySelectorAll('[data-question-ai]')) {
  for (const button of buttons) {
    const ready = button.dataset.ready === 'true';
    button.disabled = ready || questionAIPending || submittingQuiz;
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
    const report = message => { status.textContent = message; };
    if (isQuestion) {
      if (submittingQuiz || questionAIPending || button.dataset.ready === 'true') return;
      questionAIPending = true;
      syncQuestionAIButtons();
    } else {
      button.disabled = true;
    }
    if (!isQuestion) report('Получаю результат…');
    try {
      const result = await (isQuestion
        ? withElapsedTime(report, 'Gemini готовит ответ', () => request(report))
        : request(report));
      if (!result.ok) throw Error(result.error);
      apply(result.data);
      status.textContent = result.notice || (result.cached ? 'Сохранённая рекомендация ИИ' : 'Рекомендация ИИ');
    } catch (error) {
      status.textContent = error.message;
    } finally {
      if (isQuestion) {
        questionAIPending = false;
        syncQuestionAIButtons([button]);
        syncQuestionAIButtons();
      } else {
        button.disabled = button.dataset.summaryReady === 'true';
      }
    }
  };
  parent.append(button, status);
  return button;
}

function makeActivityWidget(widget) {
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
    label.append(element('span', '', widget.label), input);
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

function assignmentDraftButton(reading, status, essayForm, output, rules) {
  const format = output === 'pdf' ? 'PDF' : 'Word';
  const number = reading.title.match(/(?:тем[аеуы]\s*)?(\d+(?:\.\d+)+)/i)?.[1];
  const options = reading.reference?.topics || [];
  const matches = number ? options.filter(item => item.title.match(/^тема\s+(\d+(?:\.\d+)+)/i)?.[1] === number) : [];
  const button = element('button', 'ghost', 'Создать черновик ' + format + ' с ИИ');
  button.type = 'button';
  button.disabled = !essayForm && matches.length !== 1;
  if (button.disabled) button.title = 'Не удалось однозначно определить учебный материал по номеру темы.';
  const instructions = $('reader-content').innerText.trim();
  button.onclick = async () => {
    const source = matches[0];
    const account = accountVersion;
    const topic = essayForm ? null : source.title.replace(/^тема\s+\d+(?:\.\d+)+[. :–-]*/i, '').trim() || source.title;
    const title = reading.title || 'Задание';
    const args = essayForm
      ? [reading.reference?.course?.title || '', '', title, title, '',
         essayForm.querySelector('.activity-question-text')?.innerText.trim() || '']
      : [reading.reference.course.title, number, topic, source.title, source.url, instructions];
    button.disabled = true;
    activityRequests += 1;
    status.textContent = essayForm ? 'Готовлю черновик по условию задания…' : 'Открываю материал темы и готовлю черновик…';
    try {
      const api = window.pywebview.api;
      await requireGeminiKey(message => { status.textContent = message; });
      if (account !== accountVersion || !button.isConnected) return;
      const generate = (student = null) => withElapsedTime(
        message => { status.textContent = message; }, 'Gemini готовит черновик ' + format,
        () => api.study_assignment_doc(...args, student, output));
      let result = await generate();
      if (result.profile && account === accountVersion && button.isConnected) {
        status.textContent = 'Уточните данные для титульного листа.';
        const student = await requestAssignmentProfile(result.profile);
        if (!student || account !== accountVersion || !button.isConnected) { status.textContent = ''; return; }
        result = await generate(student);
      }
      if (!result.ok) throw Error(result.error);
      if (result.saved && account === accountVersion) playInterfaceSound('ready');
      status.textContent = !result.saved ? 'Сохранение отменено.' : result.opened
        ? 'Черновик ' + format + ' сохранён и передан на открытие.' : 'Черновик ' + format + ' сохранён. Откройте файл вручную.';
      const limit = rules?.match(/pdf[^.\n]{0,100}?не более\s+(\d+)\s+страниц/i);
      if (result.pages && limit && result.pages > Number(limit[1])) {
        status.textContent += ' В PDF ' + result.pages + ' стр. Лимит СДО — ' + limit[1] + '. ' +
          (/\.zip/i.test(rules) ? 'Упакуйте PDF в ZIP.' : 'Сократите документ перед отправкой.');
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      activityRequests -= 1;
      button.disabled = false;
    }
  };
  return button;
}

let activityRequests = 0;

function mountQuizPanels() {
  const form = $('reader-content').querySelector('.quiz-work');
  $('quiz-map').replaceChildren(...(form ? [form.questionMap] : []));
  $('quiz-toolbox').replaceChildren(...(form?.aiTools ? [form.aiTools] : []));
  $('reader-layout').classList.toggle('quiz-active', Boolean(form));
  $('reader-layout').classList.toggle('reader-split', Boolean(form || courseReference));
}

function isFinish(button) {
  return /закончить попытку|завершить попытку|finish attempt/i.test(button?.textContent || '');
}

function prepareQuiz(form, controls) {
  const cards = [...controls.querySelectorAll('.activity-question')];
  if (!cards.length) return;
  form.classList.add('quiz-work');
  form.aiTools = controls.querySelector('.study-question-tools');
  const map = element('section', 'panel quiz-index');
  form.questionMap = map;
  const grid = element('div', 'quiz-numbers');
  map.append(element('h2', '', 'Вопросы теста'), grid,
    element('small', 'muted', '✓ Есть ответ　 ≠ Расхождение с ИИ　 ⚑ Отмечен'));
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
  const buttons = cards.map((card, i) => {
    const button = element('button', '', i + 1);
    button.type = 'button';
    button.onclick = () => select(i);
    grid.append(button);
    const flag = card.querySelector('.activity-flag');
    if (flag) card.prepend(flag);
    const choices = card.querySelectorAll('.activity-choice:not(.activity-flag)');
    if (choices.length) {
      const hint = card.querySelector('.activity-choice:not(.activity-flag) input[type=checkbox]')
        ? 'Выберите один или несколько вариантов' : 'Выберите один вариант';
      card.querySelector('.activity-question-text')?.after(element('small', 'muted quiz-hint', hint));
    }
    return button;
  });
  function update() {
    let count = 0;
    cards.forEach((card, i) => {
      const marked = Boolean(card.querySelector('.activity-flag input:checked'));
      const answered = [...card.querySelectorAll('input,textarea,select')].some(input =>
        !input.closest('.activity-flag,.clear-choice') && (['checkbox','radio'].includes(input.type) ? input.checked :
          input.value.trim() && !(input.tagName === 'SELECT' && input.value === '0')));
      if (answered) count++;
      const button = buttons[i];
      const differs = answered && card.querySelector('.study-ai-suggested') &&
        [...card.querySelectorAll('.activity-choice:not(.activity-flag,.clear-choice)')].some(choice =>
          choice.querySelector('input').checked !== choice.classList.contains('study-ai-suggested'));
      button.classList.toggle('answered', answered && !differs);
      button.classList.toggle('differs', Boolean(differs));
      button.classList.toggle('flagged', marked);
      button.setAttribute('aria-current', i === current ? 'step' : 'false');
      button.setAttribute('aria-label', 'Вопрос ' + (i + 1) + (differs ? ', расхождение с ИИ' : answered ? ', есть ответ' : ', нет ответа') + (marked ? ', отмечен' : ''));
    });
    progress.value = count;
    filled.textContent = `Отвечено ${count} из ${cards.length}`;
  }
  function select(index, focus = true) {
    if (controls.disabled || !cards[index]) return;
    current = index;
    cards.forEach((card, i) => card.classList.toggle('hidden', i !== index));
    previous.disabled = !index;
    next.classList.toggle('hidden', index === cards.length - 1);
    submitters.forEach(button => button.classList.toggle('hidden', index !== cards.length - 1 && !isFinish(button)));
    position.textContent = `Вопрос ${index + 1} из ${cards.length}`;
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
    if (current < cards.length - 1 && !isFinish(event.submitter)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      select(current + 1);
    }
  });
  select(0, false);
}

function isClearChoice(widget) {
  return widget.kind === 'radio' && (String(widget.value) === '-1' ||
    /^(очистить мой выбор|сбросить выбор|clear my choice)$/i.test((widget.label || '').trim()));
}

function quizChoice(widget) {
  return ['radio','checkbox'].includes(widget.kind) && !isClearChoice(widget) && !/:flagged$/i.test(widget.name)
    && !/отметить вопрос|снять отметку|flag question/i.test(widget.label);
}

function targetText(node) {
  return typeof node === 'string' ? node : (node?.children || []).map(targetText).join('');
}

function otherQuizQuestion(group, id) {
  const options = group.widgets.filter(quizChoice);
  return {id, question: targetText(group.content).trim(), multiple: options.every(o => o.kind === 'checkbox'),
    options: options.map((o, index) => ({id:index, text:(o.caption?.length ? o.caption.map(targetText).join('') : o.label).trim()}))};
}

function renderActivityForm(data, reading) {
  const form = element('form', 'panel resource-block activity-form');
  const controls = element('fieldset');
  const status = element('p', 'muted');
  status.setAttribute('role', 'status');
  let files = [];
  form.addEventListener('input', () => { reading.workSaved = false; });
  const upload = data.upload && !new URL(reading.url).pathname.startsWith('/mod/quiz/');
  const quizUpload = data.upload && !upload;
  const essay = quizUpload && data.groups.length === 1 && data.groups[0].question;
  const actions = upload || essay ? element('div', 'answer-actions') : controls;
  const needsFile = data.upload && !data.existingCount &&
    !data.groups.some(group => group.widgets.some(w => !/:flagged$/.test(w.name)));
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
    if (data.existingCount) attachment.append(element('p', 'muted', data.existingFiles.join(', ') || 'На СДО уже есть вложения.'));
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
      const number = reading.title.match(/(?:тем[аеуы]\s*)?(\d+(?:\.\d+)+)/i)?.[1];
      draft.textContent = 'Создать черновик';
      row('answer-draft', '✧', element('strong', '', output === 'pdf' ? 'Черновик PDF с ИИ' : 'Черновик Word с ИИ'),
        element('small', '', draft.disabled ? draft.title : essay ? 'Gemini подготовит файл по условию задания. Проверьте его и прикрепите вручную.' :
          'Gemini подготовит файл по заданию и материалам темы ' + number + '. Перед отправкой его можно проверить и изменить.'), draft);
      actions.append(element('small', '', essay ? 'Проверьте вложение перед завершением попытки' : needsFile ? 'В СДО уйдёт только прикреплённый файл' : 'Проверьте ответ перед сохранением в СДО'));
    }
    const pick = element('button', 'ghost', 'Прикрепить файл');
    pick.type = 'button';
    const full = data.maxFiles > 0 && data.existingCount >= data.maxFiles;
    pick.disabled = full;
    const remove = element('button', 'ghost hidden', '×');
    remove.type = 'button';
    remove.title = 'Отменить выбор файла';
    remove.setAttribute('aria-label', remove.title);
    const selection = element('strong');
    const hint = element('small');
    row('answer-file', '▤', selection, hint, pick).append(remove);
    function refreshFiles(sizes = []) {
      const chosen = files.length > 0;
      badge.textContent = chosen ? 'Выбрано на компьютере' : data.existingCount ? 'Есть вложения в СДО' : 'Ещё не отправлен';
      selection.textContent = chosen ? files.join(', ') : full ? 'Лимит вложений достигнут' : 'Файл не выбран';
      const size = sizes.length && sizes.every(Number.isFinite) ? Math.ceil(sizes.reduce((a,b) => a+b, 0) / 1024) + ' КБ · ' : '';
      hint.textContent = chosen ? size + 'Выбрано файлов: ' + files.length : full ? 'Удалите старое вложение в СДО для замены' : 'Прикрепите готовый ответ с компьютера';
      pick.textContent = chosen ? 'Заменить' : 'Прикрепить файл';
      remove.classList.toggle('hidden', !chosen);
      for (const button of actions.querySelectorAll('button[type=submit]')) button.disabled = needsFile && !chosen && !(quizUpload && isFinish(button));
    }
    refreshFiles();
    pick.onclick = async () => {
      try {
        activityRequests += 1;
        controls.disabled = true;
        const result = await window.pywebview.api.activity_pick(data.token);
        if (!result.ok) throw Error(result.error);
        if (result.names) {
          status.textContent = '';
          files = result.names;
          if (files.length) reading.workSaved = false;
          refreshFiles(result.sizes);
        }
      } catch (error) {
        status.textContent = error.message;
      } finally {
        controls.disabled = false;
        activityRequests -= 1;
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
    for (const widget of group.widgets) {
      const control = makeActivityWidget(widget);
      if (essay && control.classList.contains("activity-flag")) continue;
      target.append(control);
      if (group.question && quizChoice(widget)) {
        choices.push({control, kind: widget.kind, text: control.querySelector('.activity-answer-caption')?.textContent.trim()});
      }
    }
    const questionText = target.querySelector('.activity-question-text');
    if (group.question && questionText?.textContent.trim() && choices.length > 1 && choices.every(choice => choice.text)) {
      quizQuestions.push({question: questionText.textContent.trim(), choices});
    }
    if (group.question) controls.append(target);
  }
  if (quizQuestions.length) {
    const tools = element('div', 'study-question-tools');
    controls.prepend(tools);
    const url = new URL(reading.originalUrl || reading.url);
    const quizId = url.searchParams.get('cmid') || url.searchParams.get('id') || url.searchParams.get('attempt') || '';
    const questions = quizQuestions.map(({question, choices}, id) => ({
      id, question, multiple: choices.every(choice => choice.kind === 'checkbox'),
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
      for (const group of pages.data) all.push(otherQuizQuestion(group, all.length));
      if (questions.length !== data.groups.filter(g => g.question).length ||
          all.some(q => !q.question || q.options.length < 2 || q.options.some(o => !o.text))) {
        throw Error('Не все вопросы имеют текст и варианты. Неполный тест не отправлен.');
      }
      if (submittingQuiz || (!form.isConnected && !parkedQuiz?.body.includes(form))) throw Error('Попытка изменилась.');
      const result = await api.study_ai('quiz:' + quizId, {questions: all, legacyScope}, cachedOnly);
      if (result.ok) result.complete = result.data.length === all.length && result.data.every(a => a.optionIds.length);
      return result;
    };
    const applyAnswers = answers => {
      for (const {questionId, optionIds} of answers) {
        if (!quizQuestions[questionId]) continue;
        quizQuestions[questionId].choices.forEach(({control}, id) => {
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
      if (answers.length && answers.every(answer => answer.optionIds.length)) aiButton.dataset.ready = 'true';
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
      const count = result.data.filter(answer => answer.questionId < questions.length && answer.optionIds.length).length;
      if (result.complete) {
        aiButton.dataset.ready = 'true';
        syncQuestionAIButtons([aiButton]);
      }
      if (count) status.textContent = `Сохранённые рекомендации: ${count} из ${questions.length}.`;
    }).catch(() => {});
  }
  if (quizUpload) controls.append(attachment);
  for (const [index, text] of data.buttons.entries()) {
    const button = element('button', 'primary', text);
    button.type = 'submit';
    button.value = String(index);
    if (upload && /^сохранить$/i.test(text)) button.textContent = 'Сохранить в СДО →';
    button.disabled = needsFile && !files.length && !(quizUpload && isFinish(button));
    actions.append(button);
  }
  if (upload || essay) controls.append(actions);
  form.append(controls, status);
  if ((!quizUpload || data.groups.length > 1) && new URL(reading.url).pathname.startsWith('/mod/quiz/')) prepareQuiz(form, controls);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (needsFile && !files.length && !(quizUpload && isFinish(event.submitter))) {
      status.textContent = 'Выберите файл для ответа.';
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
    if (isQuiz) { submittingQuiz = true; syncQuestionAIButtons(); }
    activityRequests += 1;
    controls.disabled = true;
    status.textContent = files.length ? 'Загружаю файл и сохраняю ответ…' : 'Отправляю данные в СДО…';
    try {
      const result = await window.pywebview.api.activity_submit(data.token, index, values, Boolean(files.length));
      if (version !== readerVersion) return;
      if (!result.ok) throw Error(result.error);
      const wasAttempt = quizSession === reading;
      reading.workSaved = true;
      paintReader(result.data, reading);
      const entry = progressRows.get(reading.reference?.course?.url);
      if (entry && !quizSession && !result.data.notice) {
        entry.dirty = true;
        pendingProgress.add(entry);
      }
      if (!isQuiz && data.upload) playInterfaceSound('confirm');
      if (isQuiz && !wasAttempt && quizSession === reading) playInterfaceSound('start');
      if (isQuiz && wasAttempt && !quizSession && !result.data.notice) playInterfaceSound('finish');
      $('reader-status').textContent = result.data.notice || 'СДО подтвердила действие.';
      document.querySelector('main.content').scrollTop = 0;
    } catch (error) {
      if (version !== readerVersion) return;
      status.textContent = error.message + ' Введённые ответы пока остаются на экране. Перед обновлением формы перепишите их.';
      const reload = element('button', 'ghost', 'Обновить форму');
      reload.type = 'button';
      reload.onclick = renderReader;
      form.append(reload);
    } finally {
      activityRequests -= 1;
      if (isQuiz) { submittingQuiz = false; syncQuestionAIButtons(); }
      drainProgress();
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
  if (!items.length) { empty(parent, kind === 'deadline' ? 'Сроки пока недоступны. Проверьте задания в разделе «Курсы».' : 'Пока ничего нет.'); return; }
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
      body.append(internalLink(item.title, () => follow(item.url, item.title, item)));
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
function render() {
  renderNotificationCount();
  renderMiniCalendar();
  renderProgress();
  renderItems($('home-deadlines'), model.deadlines, 'deadline');
  renderItems($('notifications-list'), model.notifications, 'notification');
  const cards = $('courses-list'); cards.replaceChildren();
  for (const course of model.courses) {
    const card = element('button', 'course-card');
    card.append(element('div', 'course-mark', '▤'), element('strong', '', course.title), element('small', '', 'Смотреть темы →'));
    card.addEventListener('click', () => openCourse(course));
    cards.append(card);
  }
  if (!model.courses.length) empty(cards, 'СДО не вернула список курсов.');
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
    const programs = await getPrograms();
    if (version !== accountVersion) return;
    const previous = selector.value;
    const hadCached = cachedPrograms.length > 0;
    if (JSON.stringify(programs) !== JSON.stringify(cachedPrograms)) {
      paintPrograms(selector, programs);
    }
    cachedPrograms = programs;
    show();
    scheduleHomeCache();
    if (!hadCached || selector.value !== previous) {
      const saved = homePlanCache.get(selector.value);
      if (saved) paintHomePlan($('home-plan'), saved);
    }
  } catch (error) {
    if (version === accountVersion && !cachedPrograms.length) $('home-program-status').textContent = error.message;
  }
}

const studentCardSeen = new Set();

function openStudentCardDialog(notice, automatic = false) {
  const key = `${accountVersion}:${notice.program}`;
  if (document.querySelector('.student-card-dialog[open]')) return;
  if (automatic && (studentCardSeen.has(key) || quizSession || parkedQuiz || submittingQuiz)) return;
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
      button.disabled = false;
    }
  });
  return button;
}

function paintHomePlan(plan, items) {
  plan.replaceChildren();
  for (const item of items) {
    if (item.student_card) { plan.append(studentCardBanner(item.student_card)); continue; }
    if (item.start_program) { plan.append(startProgramButton(item)); continue; }
    const row = element('div', 'home-plan-row');
    row.append(internalLink(item.title, () => openCurriculumCourse(item)));
    const details = [item.hours, item.control].filter(Boolean);
    if (item.teacher || details.length) {
      const line = element('small');
      if (item.teacher) line.append(curriculumTeacher(item));
      if (details.length) line.append((item.teacher ? ' · ' : '') + details.join(' · '));
      row.append(line);
    }
    plan.append(row);
  }
  if (!items.length) empty(plan, 'СДО не показала дисциплины для этой программы.');
}

async function loadHomePlan() {
  const version = ++planVersion;
  const program = $('nav-program').value;
  const plan = $('home-plan');
  const cached = homePlanCache.get(program);
  if (cached) paintHomePlan(plan, cached);
  else empty(plan, serverLoading);
  try {
    const result = await window.pywebview.api.curriculum(program);
    if (version !== planVersion) return;
    if (!result.ok) throw Error(result.error);
    if (!cached || JSON.stringify(cached) !== JSON.stringify(result.items)) paintHomePlan(plan, result.items);
    homePlanCache.set(program, result.items);
    const notice = result.items.find(item => item.student_card)?.student_card;
    if (notice) openStudentCardDialog(notice, true);
    scheduleHomeCache();
  } catch (error) {
    if (version !== planVersion) return;
    if (!cached) empty(plan, error.message);
    else plan.append(element('p', 'muted', 'Не удалось обновить. Показан последний загруженный план.'));
  }
}

const progressRows = new Map();
const progressFreshMs = 90_000;
let progressDwell;
let progressRefresh;

function saveProgress(url, data) {
  progressCache.set(url, {data, time: Date.now()});
  scheduleHomeCache();
  const entry = progressRows.get(url);
  if (entry) paintProgress(entry, data);
}

function orderedProgress() {
  return [...progressRows.values()].sort((a, b) => a.done - b.done);
}

function paintProgress(entry, data) {
  const {row, status, bar} = entry;
  const {completed, total} = data;
  const done = total > 0 && completed >= total;
  const moved = row.isConnected && entry.done !== done;
  entry.done = done;
  if (moved) {
    // Update DOM order for keyboard navigation as well as visual order.
    const order = orderedProgress();
    const next = order[order.indexOf(entry) + 1];
    $('home-progress').insertBefore(row, next?.row || null);
  }
  bar.classList.toggle('hidden', !total);
  if (!total) {
    status.textContent = 'Нет отметок СДО';
    status.removeAttribute('title');
    return;
  }
  status.textContent = (done ? 100 : Math.min(99, Math.round(100 * completed / total))) + '%';
  status.title = `Выполнено тем с отметками СДО: ${completed} из ${total}`;
  bar.max = total;
  bar.value = completed;
}

function queueProgress() {
  if (!homeCacheOwner || document.hidden || $('page-home').classList.contains('hidden')) return;
  const now = Date.now();
  const waiting = [...progressRows.values()].filter(entry =>
    !entry.done && now - (progressCache.get(entry.url)?.time || 0) >= progressFreshMs);
  waiting.sort((a, b) => (progressCache.get(a.url)?.time || 0) - (progressCache.get(b.url)?.time || 0));
  for (const entry of waiting) pendingProgress.add(entry);
  drainProgress();
}

async function drainProgress() {
  if (progressLoading || !homeCacheOwner) return;
  progressLoading = true;
  try {
    while (pendingProgress.size && !document.hidden && !quizSession && !parkedQuiz && !submittingQuiz &&
           !$('page-home').classList.contains('hidden')) {
      const entry = [...pendingProgress].find(item => item.dirty) || pendingProgress.values().next().value;
      pendingProgress.delete(entry);
      const {url, status, row} = entry;
      if (progressRows.get(url) !== entry) continue;
      const cached = progressCache.get(url);
      if (!entry.dirty && cached && Date.now() - cached.time < progressFreshMs) continue;
      if (entry.done && !entry.dirty && !progressVisible(row)) continue;
      const refresh = entry.dirty;
      entry.dirty = false;
      const version = progressVersion;
      try {
        const result = await window.pywebview.api.course_progress(url, refresh);
        if (version !== progressVersion || entry.dirty || progressCache.get(url) !== cached) continue;
        if (!result.ok) throw Error(result.error);
        saveProgress(url, result.data);
      } catch {
        if (version !== progressVersion || progressCache.get(url) !== cached) continue;
        if (!cached) status.textContent = 'Прогресс недоступен';
        else status.title = 'Не удалось обновить. Показан последний загруженный прогресс.';
      }
    }
  } finally {
    progressLoading = false;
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
document.addEventListener('visibilitychange', queueProgress);

function renderProgress() {
  ++progressVersion;
  pendingProgress.clear();
  progressRows.clear();
  clearTimeout(progressDwell);
  const panel = $('home-progress');
  panel.replaceChildren();
  if (!model.courses.length) {
    empty(panel, 'Курсы пока недоступны.');
    return;
  }
  for (const course of model.courses) {
    const url = course.url;
    if (progressRows.has(url)) continue;
    const row = element('div', 'progress-row');
    const heading = element('div', 'progress-heading');
    const status = element('small', 'progress-value', 'Загружаю…');
    const bar = element('progress', 'study-progress');
    bar.setAttribute('aria-label', course.title + ' · выполнено тем с отметками СДО');
    bar.classList.add('hidden');
    heading.append(internalLink(course.title, () => openCourse(course)), status);
    row.append(heading, bar);
    const entry = {url, row, status, bar, dirty:false, done:false};
    progressRows.set(url, entry);
    const cached = progressCache.get(url);
    if (cached) paintProgress(entry, cached.data);
  }
  panel.append(...orderedProgress().map(entry => entry.row));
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

async function loadMiniDay(date, focus = false, direction = 0) {
  const version = ++dayVersion;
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
    const result = await window.pywebview.api.student_section('calendar_day', '', url);
    if (version !== dayVersion) return;
    if (!result.ok) throw Error(result.error);
    selectedDayEvents = result.data.events || [];
    dayCache.delete(key);
    dayCache.set(key, selectedDayEvents);
    scheduleHomeCache();
    renderMiniEvents();
    if (!cached && (focus || direction)) revealContent($('mini-events'));
  } catch (error) {
    if (version === dayVersion && !cached) empty($('mini-events'), error.message);
  }
}

function openCurriculumCourse(item) {
  const url = new URL(item.url);
  openCourse({id: url.searchParams.get('id'), title: item.title, url: url.href});
}

function openCourse(course) {
  const current = document.querySelector('.page:not(.hidden)');
  if (current && current.id !== 'page-course') courseReturnPage = current.id.slice(5);
  showPage('course');
  selectCourse(course);
}

let displayedCourse = null;
async function selectCourse(course, keepVisible = false) {
  const version = ++topicVersion;
  displayedCourse = course;
  logAction('course');
  $('course-heading').textContent = course.title;
  if (!keepVisible) empty($('assignment-list'), 'Загружаю темы…');
  const id = new URL(course.url).searchParams.get('id') || course.id;
  const [result, onlyPending] = await Promise.all([
    window.pywebview.api.topics(course.url), window.pywebview.api.course_filter(id),
  ]);
  if (version !== topicVersion) return;
  if (!result.ok) { if (!keepVisible) empty($('assignment-list'), result.error); return; }
  if (result.data.progress) {
    const entry = progressRows.get(course.url);
    if (entry) {
      entry.dirty = false;
      pendingProgress.delete(entry);
    }
    saveProgress(course.url, result.data.progress);
  }
  if (!result.data.items.length) { empty($('assignment-list'), 'СДО не вернула темы курса.'); return; }
  const topics = result.data.items.map(item => Object.assign({}, item, {description: materialLabels[item.kind] || ''}));
  const reference = {course, topics};
  renderCourse(topics, id, onlyPending, (url, title, item) => {
    openMaterial(url, title, isCourseActivity(item) ? reference : null);
  }, keepVisible);
  if (result.data.overview.length) {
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
  if (curriculumLoaded && curriculumLoaded === (selectedProgram || selector.value)) return;
  curriculumLoaded = '';
  const version = ++curriculumVersion;
  const list = $('curriculum-list');
  const cached = homePlanCache.get(selectedProgram || selector.value);
  if (cached) paintCurriculum(list, cached);
  else empty(list, 'Загружаю учебный план…');
  try {
    await fillPrograms(selector);
  } catch (error) {
    if (version === curriculumVersion) empty(list, error.message);
    return;
  }
  if (version !== curriculumVersion) return;
  if (selectedProgram) selector.value = selectedProgram;
  const program = selector.value;
  const result = await window.pywebview.api.curriculum(program);
  if (version !== curriculumVersion || program !== selector.value) return;
  if (!result.ok) { if (!cached) empty(list, result.error); return; }
  curriculumLoaded = program;
  homePlanCache.set(program, result.items);
  scheduleHomeCache();
  paintCurriculum(list, result.items);
}

function paintCurriculum(list, items) {
  list.replaceChildren();
  for (const item of items) {
    if (item.student_card) { list.append(studentCardBanner(item.student_card)); continue; }
    if (item.start_program) { list.append(startProgramButton(item)); continue; }
    const card = element('article', 'course-card curriculum-card');
    const mark = item.teacher_avatar
      ? teacherPhoto(item.teacher_avatar, 'course-mark teacher-avatar')
      : element('div', 'course-mark', '◈');
    card.append(mark, internalLink(item.title, () => openCurriculumCourse(item)));
    if (item.teacher) {
      const teacher = element('p', '', 'Преподаватель: ');
      teacher.append(curriculumTeacher(item));
      card.append(teacher);
    }
    if (item.hours) card.append(element('small', '', 'Часы: ' + item.hours));
    if (item.control) card.append(element('small', '', 'Форма контроля: ' + item.control));
    if (item.grade) card.append(element('small', '', item.grade));
    list.append(card);
  }
  if (!items.length) empty(list, 'Учебный план пока недоступен.');
}
async function signedIn(result) {
  const account = ++accountVersion;
  document.querySelector('.student-card-dialog[open]')?.close();
  const cache = await window.pywebview.api.load_home_cache?.().catch(() => ({})) || {};
  if (account !== accountVersion) return;
  courseGrades.clear();
  homeCacheOwner = result.username;
  clearInterval(progressRefresh);
  progressRefresh = setInterval(queueProgress, 120_000);
  cachedPrograms = cache.programs || [];
  cachedPanels = cache.panels || {};
  cachedProfile = cache.profile || null;
  sectionCache.clear();
  for (const [map, entries] of [[homePlanCache, cache.plans], [dayCache, cache.days], [progressCache, cache.progress]]) {
    map.clear();
    for (const [key, value] of entries || []) map.set(key, value);
  }
  model = {events: [], deadlines: [], notifications: [], ...result.data, ...cachedPanels.calendar, ...cachedPanels.deadlines};
  const name = result.data.profile?.name || result.username;
  const [surname, personal, patronymic] = name.trim().split(/\s+/);
  const initials = [personal, patronymic].filter(Boolean).map(word => Array.from(word)[0].toUpperCase() + '.');
  $('account-name').textContent = initials.length ? [surname, initials.join('')].join(' ') : name;
  $('account-name').title = name;
  $('account-avatar').textContent = (personal || name).charAt(0).toUpperCase();
  $('client-caption').classList.remove('hidden');
  $('login').classList.add('hidden'); $('app').classList.remove('hidden');
  $('password').value = '';
  render();
  if (cachedPrograms.length) {
    paintPrograms($('nav-program'), cachedPrograms);
    $('nav-program-label').classList.remove('hidden');
    showProgramName();
    const saved = homePlanCache.get($('nav-program').value);
    if (saved) paintHomePlan($('home-plan'), saved);
  }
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
  if (cachedDashboard) {
    const result = await window.pywebview.api.refresh();
    if (account !== accountVersion) return;
    if (result.ok) {
      model = {...result.data, ...cachedPanels.calendar, ...cachedPanels.deadlines};
      render();
    }
  }
  scheduleHomeCache();
  await loadDashboardPanels(account);
  if (account !== accountVersion) return;
  await loadMiniDay(selectedDay);
  if (account !== accountVersion) return;
  await loadAccountAvatar(account).catch(() => {});
  if (account !== accountVersion) return;
  await renderHomePrograms();
  if (account === accountVersion) await loadHomePlan();
}

async function loadDashboardPanels(account) {
  const api = window.pywebview.api;
  if (!api.dashboard_panel) return;
  if (!cachedPanels.deadlines) empty($('home-deadlines'), serverLoading);
  empty($('notifications-list'), serverLoading);
  for (const panel of ['deadlines', 'calendar', 'notifications']) {
    if (account !== accountVersion) break;
    try {
      const result = await api.dashboard_panel(panel);
      if (account !== accountVersion) break;
      if (!result.ok) throw Error(result.error);
      Object.assign(model, result.data);
      if (panel !== 'notifications') { cachedPanels[panel] = result.data; scheduleHomeCache(); }
      if (panel === 'calendar') renderMiniCalendar();
      if (panel === 'deadlines') renderItems($('home-deadlines'), model.deadlines, 'deadline');
      if (panel === 'notifications') {
        renderNotificationCount();
        renderItems($('notifications-list'), model.notifications, 'notification');
      }
    } catch (error) {
      if (account !== accountVersion) break;
      if (panel === 'deadlines' && !cachedPanels.deadlines) empty($('home-deadlines'), error.message);
      if (panel === 'notifications') empty($('notifications-list'), error.message);
    }
  }
}

async function loadAccountAvatar(version) {
  const result = await window.pywebview.api.student_section('profile');
  if (version !== accountVersion || !result.ok) return;
  rememberProfile(result.data);
}

function rememberProfile(data) {
  cachedProfile = data;
  scheduleHomeCache();
  if (!data.identity.avatar) return;
  const image = element('img');
  image.src = data.identity.avatar;
  image.alt = '';
  $('account-avatar').replaceChildren(image);
}

async function init() {
  logAction('startup', 'bridge_ready');
  requestAnimationFrame(() => requestAnimationFrame(() => logAction('startup', 'frame_ready')));
  showReleaseStatus().catch(() => logAction('ui_error', 'release_status_failed'));
  const settings = await window.pywebview.api.settings();
  logAction('startup', 'settings_ready');
  nativeDrag = settings.nativeDrag === true;
  $('notification-sounds').checked = settings.sounds === true;
  applyAppearance(settings.theme);
  savedAppearance = document.body.dataset.theme;
  const result = await window.pywebview.api.bootstrap();
  logAction('startup', 'bootstrap_ready');
  $('username').value = result.username || '';
  if (result.saved) {
    $('resume-state').classList.remove('hidden'); $('login-form').classList.add('hidden');
    const resumed = await window.pywebview.api.resume();
    $('resume-state').classList.add('hidden'); $('login-form').classList.remove('hidden');
    if (resumed.ok) await signedIn(resumed);
    else $('login-status').textContent = resumed.error || 'Не удалось войти автоматически';
  }
  $('log-path').textContent = await window.pywebview.api.get_log_path();
}

const updateStatus = $('settings-update-status');
const retryUpdate = $('check-for-update');
const installUpdate = $('install-update');
const updateDialog = $('update-dialog');
const updateContinue = $('update-continue');
let updateBusy = false;
let updateInstalling = false;
let updateInstallError = '';

function workBlocksUpdate() {
  return Boolean(quizSession || parkedQuiz || submittingQuiz || activityRequests ||
    pendingReferenceSections.size || questionAIPending || documentBusy ||
    document.querySelector('dialog[open]:not(#update-dialog)') ||
    [...readerHistory, ...(quickReturn?.reader?.history || [])].some(reading => {
      if (reading.section !== 'material') return false;
      const path = new URL(reading.url).pathname;
      if (path.startsWith('/mod/quiz/')) {
        return reading === readerHistory.at(-1) && /\/(?:attempt|summary)\.php$/.test(path);
      }
      return !reading.workSaved && isCourseActivity({kind: path.split('/')[2], title: reading.title});
    }));
}

function paintUpdate(result) {
  const blocked = workBlocksUpdate();
  installUpdate.classList.toggle('hidden', !result.ready);
  installUpdate.disabled = blocked || updateBusy || updateInstalling;
  retryUpdate.disabled = Boolean(result.working || updateBusy || updateInstalling);
  const version = result.version?.replace(/^(\d+\.\d+)\.0$/, '$1');
  updateStatus.textContent = result.error || (result.working ? 'Проверяю и скачиваю обновление…'
    : result.ready ? (blocked ? 'Обновление скачано. Установлю его после завершения работы.'
        : 'Версия v' + version + ' скачана и проверена.')
    : 'Доступных обновлений нет.');

  if (updateInstalling) return;
  if (homeCacheOwner && !blocked && result.working && version && !result.error) {
    showUpdateDialog('Скачиваю обновление ' + version + ' с GitHub…');
  } else if (updateDialog.open && !result.ready) {
    if (result.error) showUpdateDialog(result.error, true);
    else if (!updateBusy) updateDialog.close();
  }
}

function showUpdateDialog(message, failed = false) {
  $('update-dialog-status').textContent = message;
  $('dialog-update-progress').classList.toggle('hidden', failed);
  updateContinue.classList.toggle('hidden', !failed);
  if (!updateDialog.open) updateDialog.showModal();
}

updateDialog.addEventListener('cancel', event => event.preventDefault());
updateContinue.addEventListener('click', () => updateDialog.close());

async function installReadyUpdate() {
  if (workBlocksUpdate() || updateBusy || updateInstalling) return;
  updateInstalling = true;
  updateInstallError = '';
  installUpdate.disabled = retryUpdate.disabled = true;
  showUpdateDialog('Устанавливаю обновление. ОСЭК откроется заново…');
  try {
    const result = await window.pywebview.api.install_update();
    if (result.ok) return;
    throw Error(result.error);
  } catch (error) {
    updateInstalling = false;
    updateInstallError = error.message || 'Не удалось установить обновление.';
    paintUpdate({ready: true, error: updateInstallError});
    showUpdateDialog(updateInstallError, true);
  }
}

async function refreshUpdateDisplay() {
  if (updateBusy || updateInstalling) return;
  const result = await window.pywebview.api.check_for_update();
  if (updateBusy || updateInstalling) return;
  paintUpdate(updateInstallError && result.ready ? {...result, error: updateInstallError} : result);
  if (homeCacheOwner && result.ready && !result.error && !updateInstallError) await installReadyUpdate();
}

async function showReleaseStatus() {
  $('app-version').textContent = await window.pywebview.api.app_version();
  window.setInterval(() => refreshUpdateDisplay().catch(() => {}), 1000);
  await refreshUpdateDisplay();
}

retryUpdate.addEventListener('click', async () => {
  updateInstallError = '';
  updateBusy = true;
  paintUpdate({working: true});
  try {
    await window.pywebview.api.refresh_update();
  } catch {
    paintUpdate({error: 'Не удалось проверить обновления. Повторите попытку.'});
  } finally {
    updateBusy = false;
    await refreshUpdateDisplay().catch(() => {});
  }
});

installUpdate.addEventListener('click', installReadyUpdate);

function fitNavigation(group) {
  const menu = group.querySelector('.nav-popover');
  menu.style.setProperty('--popover-shift', '0px');
  const rect = menu.getBoundingClientRect();
  const width = document.documentElement.clientWidth;
  const shift = Math.max(8 - rect.left, Math.min(0, width - 8 - rect.right));
  menu.style.setProperty('--popover-shift', shift + 'px');
  menu.style.setProperty('--popover-max-height', Math.max(0, window.innerHeight - rect.top - 8) + 'px');
}

for (const group of navGroups) {
  group.querySelector('summary').addEventListener('click', event => {
    event.preventDefault();
    if (document.activeElement instanceof HTMLSelectElement) document.activeElement.blur();
    closeNavigation(group);
    group.open = !group.open;
    if (group.open) fitNavigation(group);
  });
}
window.addEventListener('resize', () => {
  for (const group of navGroups) {
    if (group.open) fitNavigation(group);
  }
});
document.addEventListener('click', event => {
  if (!event.target.closest('.nav-group')) closeNavigation();
});
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  const open = navGroups.find(group => group.open);
  if (open) {
    closeNavigation();
    open.querySelector('summary').focus();
  }
});
$('nav-program').addEventListener('change', () => {
  showProgramName();
  loadHomePlan();
});
$('course-back').addEventListener('click', () => showPage(courseReturnPage));
document.querySelectorAll('[data-page]').forEach(button => {
  button.addEventListener('click', () => {
    if (submittingQuiz) return;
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
  button.addEventListener('click', () => !submittingQuiz && showResource(button.dataset.section, '', '', button.hasAttribute('data-program') ? $('nav-program').value : ''));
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
$('curriculum-program').addEventListener('change', () => {
  selectHomeProgram($('curriculum-program').value);
  loadCurriculum();
});
$('reader-back').addEventListener('click', () => {
  if (submittingQuiz) return;
  if (quizSession === readerHistory.at(-1) && quizSession) {
    const previous = readerHistory[0].returnPage;
    showPage(previous === 'reader' ? 'course' : previous);
    return;
  }
  const reading = readerHistory.pop();
  if (readerHistory.length) {
    renderReader();
  } else {
    showPage(reading.returnPage);
    if (reading.returnPage === 'course' && displayedCourse) {
      selectCourse(displayedCourse, true);
    }
    if (reading.returnPage === 'resources') {
      document.querySelector(`[data-section="${activeResource}"]`)?.classList.add('active');
    }
    document.querySelector('main.content').scrollTop = reading.returnScroll;
  }
});
$('login-form').addEventListener('submit', async event => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector('button[type="submit"]');
  if (submit.disabled) return;
  const status = $('login-status');
  const login = window.pywebview?.api?.login;
  if (!login) {
    status.textContent = 'Не удалось подключить интерфейс входа. Перезапустите приложение.';
    return;
  }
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
    submit.disabled = false;
  }
});
$('logout').addEventListener('click', async () => {
  quizSession = parkedQuiz = quickReturn = null;
  updateQuizBanner();
  await window.pywebview.api.logout();
  clearTimeout(cacheTimer);
  homeCacheOwner = '';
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
  document.querySelector('.student-card-dialog[open]')?.close();
  ++progressVersion;
  ++planVersion;
  clearTimeout(progressDwell);
  clearInterval(progressRefresh);
  progressRows.clear();
  progressCache.clear();
  homePlanCache.clear();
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
  messagesLoaded = false;
  curriculumLoaded = '';
  showPage('home');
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
  $('ai-clear').disabled = !config.active;
  $('ai-clear-all').disabled = !config.profiles.length;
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
  const safe = ['graphite', 'night', 'cobalt', 'cream', 'pine', 'plum'].includes(theme) ? theme : 'graphite';
  document.body.dataset.theme = safe;
  document.body.classList.toggle('light', safe === 'cobalt' || safe === 'cream');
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

async function loadConversations() {
  const version = ++conversationListVersion;
  $('back-to-conversations').classList.add('hidden');
  empty($('conversation-list'), 'Загружаю переписки…');
  const result = await window.pywebview.api.conversations();
  if (version !== conversationListVersion) return;
  if (!result.ok) { empty($('conversation-list'), result.error); return; }
  paintConversations(result.items);
  revealContent($('conversation-list'));
}

window.refreshInbox = (owner, kind, data) => {
  if (!homeCacheOwner || owner !== homeCacheOwner) return;
  if (kind === 'messages') {
    if (!$('back-to-conversations').classList.contains('hidden')) return;
    if (messagesLoaded) paintConversations(data);
    return;
  }
  if (kind !== 'notifications') return;
  model.unread_notifications = data.unread;
  renderNotificationCount();
  if (JSON.stringify(model.notifications) === JSON.stringify(data.items)) return;
  const list = $('notifications-list');
  const opened = new Set(model.notifications.filter((item, index) => list.children[index]?.open).map(item => item.id));
  model.notifications = data.items;
  renderItems(list, model.notifications, 'notification');
  data.items.forEach((item, index) => {
    if (item.id && opened.has(item.id)) list.children[index].open = true;
  });
};

function paintConversations(items) {
  messagesLoaded = true;
  const list = $('conversation-list'); list.replaceChildren();
  for (const item of items) {
    const row = element('button', 'conversation-row', item.name + (item.unread ? ` · ${item.unread} новых` : ''));
    row.dataset.conversationId = item.id;
    row.addEventListener('click', () => openConversation(item));
    list.append(row);
  }
  if (!items.length) empty(list, 'Переписок пока нет.');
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
  for (const person of result.data) {
    const row = element('button', 'conversation-row', person.name);
    row.addEventListener('click', () => openConversation(person));
    list.append(row);
  }
  if (!result.data.length) empty(list, 'СДО не нашла собеседников.');
});
$('back-to-conversations').addEventListener('click', () => {
  $('people-search-input').value = '';
  loadConversations();
});

async function openConversation(item) {
  currentConversation = item;
  logAction('message_open');
  $('conversation-title').textContent = item.name;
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
    if (row) row.textContent = item.name;
  } catch (error) {
    if (account === accountVersion && currentConversation === item) showMessage(error.message || 'Не удалось отметить переписку прочитанной');
  }
}
$('message-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!currentConversation) return;
  const text = $('message-text').value.trim();
  if (!text) return;
  const conversation = currentConversation;
  $('message-form').querySelector('button').disabled = true;
  let result;
  try {
    result = conversation.id
      ? await window.pywebview.api.send_message(conversation.id, text)
      : await window.pywebview.api.send_to_user(conversation.userId, text);
  } finally {
    $('message-form').querySelector('button').disabled = false;
  }
  logAction('message_send', result.ok ? 'success' : 'failed');
  if (!result.ok) { showMessage(result.error); return; }
  if (currentConversation !== conversation) return;
  $('message-text').value = '';
  if (conversation.id) {
    await openConversation(conversation);
  } else {
    empty($('conversation-messages'), 'СДО подтвердила отправку. Новая беседа появится в списке переписок.');
    await loadConversations();
  }
});

const documentGroups = {
  general: {
    indexes: [['plumb', 'Plumb Search', 'Публичный индекс сайтов · совпадения в поисковых выдержках.'],
      ['wiki', 'Википедия', 'Русская или английская Википедия · текст найденных страниц.']],
    services: [['Text.ru', 'Бесплатная проверка текста с лимитами.', 'https://text.ru/antiplagiat'],
      ['Advego Plagiatus', 'Бесплатная онлайн-проверка текста; есть отдельная программа.', 'https://advego.com/antiplagiat/'],
      ['eTXT', 'Есть бесплатная онлайн-проверка с ограничениями.', 'https://www.etxt.ru/antiplagiat/'],
      ['Content Watch', 'Бесплатная проверка текста без регистрации, с дневным лимитом.', 'https://content-watch.ru/text/'],
      ['DupliChecker', 'Есть бесплатная проверка текста или файла с лимитом.', 'https://www.duplichecker.com/']],
  },
  academic: {
    indexes: [['doaj', 'DOAJ', 'Открытые научные журналы · совпадения в аннотациях.'],
      ['wiki', 'Википедия', 'Справочные материалы · текст найденных страниц.']],
    services: [['Антиплагиат.ру', 'Тариф «Бесплатный»: открытый интернет и краткий отчёт. Требуется аккаунт.', 'https://antiplagiat.ru/'],
      ['Quetext', 'Бесплатный тариф для коротких текстов. Подходит для проверки фрагмента работы.', 'https://www.quetext.com/'],
      ['Руконтекст', 'Проверка через учебное заведение по билету преподавателя. Самостоятельная проверка платная.', 'https://text.rucont.ru/'],
      ['ВКР-ВУЗ.РФ', 'Требуется учётная запись от учебного заведения. Ссылка ведёт на инструкцию вуза.', 'https://kbsu.ru/wp-content/uploads/2016/04/Instruktsiya-dlya-obuchayushhihsya-i-prepodavatelej-na-platforme-VKR-VUZ.-RF.pdf', 'Открыть инструкцию ↗']],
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
      row.append(element('blockquote', '', (match.page ? `Стр. ${match.page} · ` : '') + match.text));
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
  if (documentBusy) return;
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
  if (documentBusy || !chosenDocument) return;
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
