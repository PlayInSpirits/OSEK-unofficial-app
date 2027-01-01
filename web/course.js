'use strict';

const courseSymbols = {
  forum: 'M3 4h18v13H10l-6 4v-4H3Z M7 9h10M7 12h6',
  topic: 'M3 4h14a3 3 0 0 1 3 3v13H6a3 3 0 0 1-3-3Z M3 17q0-2 3-2h14M13 4v7l2-2 2 2V4M6 8h4',
  video: 'M4 15H2V3h20v12h-2M5 10l7-3 7 3-7 3Z M8 12v2a4 4 0 0 0 8 0v-2M19 10v4M5 22q1-4 7-4t7 4',
  work: 'M14 4H4v17h16v-8M9 12l9-9 3 3-9 9-4 1ZM16 5l3 3',
  quiz: 'M4 3h16v18H4Z M7 8l1 1 2-3M13 8h4M7 15l1 1 2-3M13 15h4',
  final: 'M2 9l10-5 10 5-10 5ZM6 11v6q6 5 12 0v-6M22 9v8',
  page: 'M4 3h11l5 5v13H4ZM14 3v6h6M8 13h8M8 17h6',
  reading: 'M2 5q5-2 10 1 5-3 10-1v14q-5-2-10 1-5-3-10-1ZM12 6v14',
};

function courseIcon(item) {
  if (item.locked) return element('div', 'item-icon', '🔒');
  let type = 'reading';
  if (/^(askquest|forum)$/.test(item.kind) || /задать вопрос/i.test(item.title)) type = 'forum';
  else if (/^видео\s*лекци/i.test(item.title) || item.kind === 'mvideo') type = 'video';
  else if (/^assign/.test(item.kind) || /^(самостоятельная работа|задание\s*\d)/i.test(item.title)) type = 'work';
  else if (item.kind === 'quiz') type = /итогов/i.test(item.title) ? 'final' : 'quiz';
  else if (/^тема\s/i.test(item.title)) type = 'topic';
  else if (item.kind === 'page') type = 'page';
  const icon = element('div', 'item-icon symbol-' + type);
  icon.innerHTML = '<svg aria-hidden="true" width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="' + courseSymbols[type] + '"/></svg>';
  return icon;
}

// Keep only confirmed aggregate results for this login. A review is a single attempt.
const courseGrades = new Map();
function numericResult(text) {
  const match = text.match(/(\d+(?:[.,]\d+)?)\s*(?:из|\/)\s*(\d+(?:[.,]\d+)?)/i);
  if (!match || !Number(match[2].replace(',', '.'))) return null;
  return {label:match[0], ratio:Number(match[1].replace(',', '.')) / Number(match[2].replace(',', '.'))};
}

function gradeTone(mark, pass, threshold) {
  if (pass === false || (threshold && mark && mark.ratio < threshold.ratio)) return 'bad';
  if (pass !== true && !(threshold && mark)) return '';
  if (!mark || mark.ratio >= .9) return 'good';
  return mark.ratio >= .7 ? 'yellow' : 'orange';
}

function colorQuizGrades(content, url) {
  const paragraphs = [...content.querySelectorAll('.quiz-start-rules p')];
  const limit = paragraphs.find(p => /^Проходная оценка/i.test(p.textContent));
  const threshold = limit && numericResult(limit.textContent);
  const verdict = paragraphs.find(p => /^(?:Тест:?\s*)?(?:не ?)?(?:сдан|зач[её]т|зачт[её]но)[.!]?$/i.test(p.textContent));
  const pending = paragraphs.find(p => /^(?:Статус:?\s*)?(?:на\s+оценивани[ие]|ожидает\s+проверк[иу]|на\s+проверк[еи])[.!]?$/i.test(p.textContent.trim()));
  const pass = verdict ? !/не ?(?:сдан|зач)/i.test(verdict.textContent) : null;
  const waiting = Boolean(pending) && pass !== true;
  const grade = paragraphs.find(p => /^(Полученная оценка|Баллы):/i.test(p.textContent));
  const mark = grade && numericResult(grade.textContent);
  if (grade) grade.dataset.tone = waiting ? 'yellow' : gradeTone(mark, pass, threshold);
  if (verdict) verdict.dataset.tone = gradeTone(mark, pass, threshold);
  if (pending) pending.dataset.tone = 'yellow';
  const address = new URL(url);
  const id = address.searchParams.get('id');
  if (id && address.pathname === '/mod/quiz/view.php') {
    courseGrades.delete(id);
    if (mark || verdict || waiting) courseGrades.set(id, {mark, pass, threshold, waiting});
  } else if (id && /^\/mod\/assign(?:auto|practice)?\/view\.php$/.test(address.pathname)) {
    const rows = [...content.querySelectorAll('tr')];
    const rowValue = labelRe => {
      const row = rows.find(r => r.cells.length >= 2 && labelRe.test(r.cells[0].textContent.trim()));
      return row ? row.cells[1].textContent.replace(/\s+/g, ' ').trim() : '';
    };
    const findRow = labelRe => rows.find(r => r.cells.length >= 2 && labelRe.test(r.cells[0].textContent.trim()));
    const answerRow = findRow(/^(?:состояние\s+ответа|ответ\s+на\s+задание)/i);
    const answerCell = answerRow?.cells[1];
    const answerState = answerCell ? answerCell.textContent.replace(/\s+/g, ' ').trim() : '';
    const hasAnswerFile = Boolean(answerCell && (
      answerCell.querySelector('a[href*="/pluginfile.php/"]')
      || /\.(?:docx?|pdf|zip|rar|7z|rtf|odt|txt|xlsx?|pptx?|jpe?g|png)\b/i.test(answerState)
    ));
    const gradeState = rowValue(/^(?:состояние\s+оценивани|оценка)/i);
    const hasSubmitted = (/отправлено\s+для\s+оценивани|ответ\s+прикрепл[её]н|на\s+проверк[еи]|ожидает\s+проверк|submitted\s+for\s+grading/i.test(answerState) || hasAnswerFile)
      && !/не\s+отправлено|нет\s+ответа|черновик/i.test(answerState);
    const assignMark = numericResult(gradeState);
    const graded = /оценено|зачт[её]но|не\s+зачт[её]но/i.test(gradeState) && !/не\s+оценено/i.test(gradeState);
    courseGrades.delete(id);
    if (hasSubmitted && !graded && !assignMark) {
      courseGrades.set(id, {mark: null, pass: null, threshold: null, waiting: true, waitingLabel: 'Отправлено · На проверке'});
    }
  }
  for (const table of content.querySelectorAll('.quiz-results-overview')) {
    const rows = [...table.rows];
    const feedback = rows.find(row => /^Отзыв$/i.test(row.cells[0]?.textContent.trim()));
    const text = feedback?.cells[1]?.textContent || '';
    const passed = /не сдан|не зачт[её]н/i.test(text) ? false : /тест сдан|зачт[её]н/i.test(text) ? true : null;
    const required = rows.find(row => /^Проходная оценка/i.test(row.cells[0]?.textContent.trim()));
    const minimum = numericResult(required?.cells[1]?.textContent || '') || courseGrades.get(address.searchParams.get('cmid'))?.threshold;
    for (const row of rows) {
      if (row.cells.length !== 2 || !/^(Баллы|Оценка)$/i.test(row.cells[0].textContent.trim())) continue;
      const cell = row.cells[1];
      cell.dataset.tone = gradeTone(numericResult(cell.textContent), passed, minimum);
    }
  }
}

function courseState(item, required) {
  const raw = item.completion || '';
  const isGradedItem = item.kind === 'quiz' || /^assign/.test(item.kind || '');
  let saved = isGradedItem && item.url && courseGrades.get(new URL(item.url).searchParams.get('id'));
  const itemMark = numericResult(item.grade || '');
  if (saved?.waiting) {
    if (item.completed === true || (itemMark && (!saved.mark || itemMark.label !== saved.mark.label))) saved = null;
  } else if (item.grade || (saved?.pass === false && item.completed) ||
      (saved?.pass && item.completed === false)) {
    saved = null;
  }
  const mark = itemMark || saved?.mark;
  const verdict = /^(зач[её]т|зачт[её]но|сдан)$/i.test(item.grade || raw);
  const waitingText = /ожидает проверк|на проверке|ожидается проверка|на оценивани|ещ[её] не оценен|awaiting grading/i.test(raw + ' ' + (item.grade || ''));
  const waiting = Boolean(saved?.waiting) || (!verdict && waitingText);
  const failed = !waiting && /не удалось выполнить|failed:|незач[её]т|не зачт[её]н|не сдан/i.test(raw + ' ' + (item.grade || ''));
  const pass = failed ? false : waiting ? null : verdict ? true : saved?.pass;
  const goals = raw.split(/(?=(?:Надо сделать|Выполнено|Не удалось выполнить|Done|To do|Failed)\s*:)/i)
    .filter(part => /^(?:Надо сделать|Сделать|To do)\s*:/i.test(part))
    .map(part => part.slice(part.indexOf(':') + 1).trim()).filter(goal => !/^завершить$/i.test(goal));
  const done = !waiting && pass !== false && (item.completed ?? pass ?? false);
  const tracked = item.completed != null || required || waiting || pass != null;
  const waitingBadge = saved?.waitingLabel || (saved?.waiting || /на оценивани|не оценен/i.test(raw + ' ' + (item.grade || '')) ? 'На оценивании' : 'Надо сделать');
  const label = pass === false ? 'Не засчитано' + (/проходной балл/i.test(raw) ? ' · Проходной балл не получен' : '')
    : done ? 'Выполнено' : waiting ? waitingBadge : ['Надо сделать', ...new Set(goals)].join(' · ');
  return {tracked, done, waiting, label, tone:pass === false ? 'bad' : done ? 'good' : waiting ? 'yellow' : 'todo',
    grade:mark?.label || (waiting ? '' : item.grade) || (pass != null && !failed && !waiting ? (pass ? 'Зачёт' : 'Незачёт') : ''),
    gradeColor:waiting ? 'yellow' : gradeTone(mark, pass ?? (done && /проходной балл/i.test(raw) ? true : null), saved?.threshold)};
}

function addCourseState(body, state) {
  if (state.tracked) {
    const note = element('small', 'course-state', state.label);
    note.dataset.tone = state.tone;
    if (state.waiting) {
      note.classList.add('waiting');
      note.title = 'Ожидается проверка преподавателем';
      note.setAttribute('aria-label', note.title);
    }
    body.append(note);
  }
  if (state.grade) {
    const grade = element('small', 'course-grade', state.grade);
    grade.dataset.tone = state.gradeColor;
    body.append(grade);
  }
}

function renderCourse(topics, id, onlyPending, follow, refresh) {
  const list = $('assignment-list');
  const collapsed = new Set(refresh ? [...list.querySelectorAll('details:not([open])')].map(d => d.dataset.key) : []);
  const filter = element('label', 'course-filter');
  const box = element('input');
  box.type = 'checkbox';
  box.checked = onlyPending === true;
  const error = element('small');
  filter.append(box, 'Только невыполненные', error);
  list.replaceChildren(filter);
  const required = new Set(topics.flatMap(item => item.required_topics || []));
  const groups = [];
  for (const item of topics) {
    if (item.kind === 'раздел') groups.push({title:item.title, items:[]});
    else {
      if (!groups.length) groups.push({title:'О дисциплине', items:[]});
      groups.at(-1).items.push({...item, state:courseState(item, required.has(item.title))});
    }
  }
  const emptyNote = element('p', 'muted', 'Нет невыполненных заданий и обязательных тем.');
  for (const [index, group] of groups.entries()) {
    if (!group.items.length) continue;
    const section = element('details', 'course-part');
    section.dataset.key = String(index);
    section.open = !collapsed.has(section.dataset.key);
    const header = element('summary', 'topic-section-title', group.title);
    const tracked = group.items.filter(item => item.state.tracked);
    if (tracked.length) {
      const completed = tracked.filter(item => item.state.done).length;
      const count = element('span', 'course-count', completed + ' из ' + tracked.length);
      const bar = element('progress');
      bar.max = tracked.length;
      bar.value = completed;
      bar.setAttribute('aria-label', 'Выполнено в разделе');
      count.prepend(bar);
      header.append(count);
    }
    const rows = element('div');
    renderItems(rows, group.items, 'course', follow);
    section.append(header, rows);
    list.append(section);
  }
  list.append(emptyNote);
  function apply() {
    for (const section of list.querySelectorAll('.course-part')) {
      for (const row of section.querySelectorAll('.item')) row.hidden = box.checked && !row.hasAttribute('data-pending');
      section.hidden = !section.querySelector('.item:not([hidden])');
    }
    emptyNote.hidden = !!list.querySelector('.course-part:not([hidden])');
  }
  box.onchange = async () => {
    apply();
    box.disabled = true;
    const stored = await window.pywebview.api.course_filter(id, box.checked).catch(() => null);
    error.textContent = stored === box.checked ? '' : 'Не удалось сохранить фильтр';
    box.disabled = false;
  };
  apply();
}
