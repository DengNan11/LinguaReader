const state = {
  books: [],
  chapters: [],
  languages: [],
  selectedLanguageCode: "en",
  splitMode: "outline2",
  prompts: [],
  promptId: "auto",
  selectedBookId: null,
  selectedChapterId: null,
  selectedChapter: null,
  currentTranslationId: null,
};

const builtInLanguages = [
  { code: "en", name: "English", label: "英文" },
  { code: "ja", name: "Japanese", label: "日文" },
  { code: "es", name: "Spanish", label: "西班牙文" },
  { code: "it", name: "Italian", label: "意大利文" },
  { code: "fr", name: "French", label: "法文" },
  { code: "de", name: "German", label: "德文" },
  { code: "ko", name: "Korean", label: "韩文" },
  { code: "pt", name: "Portuguese", label: "葡萄牙文" },
  { code: "ru", name: "Russian", label: "俄文" },
  { code: "zh-cn", name: "Simplified Chinese", label: "简体中文" },
];

const els = {
  fileInput: document.querySelector("#fileInput"),
  splitModeSelect: document.querySelector("#splitModeSelect"),
  promptSelect: document.querySelector("#promptSelect"),
  newPromptBtn: document.querySelector("#newPromptBtn"),
  editPromptBtn: document.querySelector("#editPromptBtn"),
  promptEditor: document.querySelector("#promptEditor"),
  promptIdInput: document.querySelector("#promptIdInput"),
  promptLabelInput: document.querySelector("#promptLabelInput"),
  promptTemperatureInput: document.querySelector("#promptTemperatureInput"),
  promptDescriptionInput: document.querySelector("#promptDescriptionInput"),
  promptSystemInput: document.querySelector("#promptSystemInput"),
  promptUserInput: document.querySelector("#promptUserInput"),
  savePromptBtn: document.querySelector("#savePromptBtn"),
  closePromptEditorBtn: document.querySelector("#closePromptEditorBtn"),
  languageSelect: document.querySelector("#languageSelect"),
  languageInput: document.querySelector("#languageInput"),
  addLanguageBtn: document.querySelector("#addLanguageBtn"),
  bookList: document.querySelector("#bookList"),
  reparseBookBtn: document.querySelector("#reparseBookBtn"),
  deleteBookBtn: document.querySelector("#deleteBookBtn"),
  glossaryText: document.querySelector("#glossaryText"),
  saveGlossaryBtn: document.querySelector("#saveGlossaryBtn"),
  chapterList: document.querySelector("#chapterList"),
  bookTitle: document.querySelector("#bookTitle"),
  chapterTitle: document.querySelector("#chapterTitle"),
  targetHeader: document.querySelector("#targetHeader"),
  translateBtn: document.querySelector("#translateBtn"),
  retranslateBtn: document.querySelector("#retranslateBtn"),
  cancelTranslateBtn: document.querySelector("#cancelTranslateBtn"),
  downloadChapterBtn: document.querySelector("#downloadChapterBtn"),
  downloadBookBtn: document.querySelector("#downloadBookBtn"),
  status: document.querySelector("#status"),
  sourceText: document.querySelector("#sourceText"),
  translationText: document.querySelector("#translationText"),
};

function loadLanguages() {
  const custom = JSON.parse(localStorage.getItem("customLanguages") || "[]");
  state.languages = [...builtInLanguages, ...custom];
  state.selectedLanguageCode = localStorage.getItem("selectedLanguageCode") || "en";
  if (!state.languages.some((language) => language.code === state.selectedLanguageCode)) {
    state.selectedLanguageCode = "en";
  }
}

function loadSplitMode() {
  state.splitMode = localStorage.getItem("splitMode") || "outline2";
  els.splitModeSelect.value = state.splitMode;
}

async function loadPrompts() {
  try {
    const data = await api("/api/prompts");
    state.prompts = data.prompts || [];
  } catch (_error) {
    state.prompts = [
      { id: "novel", label: "小说" },
      { id: "academic", label: "论文" },
    ];
  }
  state.promptId = localStorage.getItem("promptId") || "auto";
  renderPrompts();
}

function effectivePromptId() {
  if (state.promptId !== "auto") return state.promptId;
  return state.splitMode === "outline2" ? "academic" : "novel";
}

function renderPrompts() {
  els.promptSelect.innerHTML = "";
  const auto = document.createElement("option");
  auto.value = "auto";
  auto.textContent = "自动";
  els.promptSelect.appendChild(auto);
  for (const prompt of state.prompts) {
    const option = document.createElement("option");
    option.value = prompt.id;
    option.textContent = prompt.label || prompt.id;
    els.promptSelect.appendChild(option);
  }
  els.promptSelect.value = state.promptId;
}

function showPromptEditor(prompt = null, isNew = false) {
  els.promptEditor.classList.remove("hidden");
  els.promptIdInput.disabled = !isNew;
  els.promptIdInput.value = prompt?.id || "";
  els.promptLabelInput.value = prompt?.label || "";
  els.promptTemperatureInput.value = prompt?.temperature ?? 0.3;
  els.promptDescriptionInput.value = prompt?.description || "";
  els.promptSystemInput.value = prompt?.system_prompt || "";
  els.promptUserInput.value = prompt?.user_prompt_template || "";
}

function promptEditorPayload() {
  return {
    id: els.promptIdInput.value.trim(),
    label: els.promptLabelInput.value.trim(),
    temperature: Number(els.promptTemperatureInput.value || 0.3),
    description: els.promptDescriptionInput.value.trim(),
    system_prompt: els.promptSystemInput.value.trim(),
    user_prompt_template: els.promptUserInput.value.trim(),
  };
}

function saveCustomLanguages() {
  const custom = state.languages.filter(
    (language) => !builtInLanguages.some((item) => item.code === language.code),
  );
  localStorage.setItem("customLanguages", JSON.stringify(custom));
}

function selectedLanguage() {
  return state.languages.find((language) => language.code === state.selectedLanguageCode) || builtInLanguages[0];
}

function targetQuery(extra = {}) {
  const language = selectedLanguage();
  const params = new URLSearchParams({
    target_language: language.code,
    target_language_name: language.name,
    prompt_id: effectivePromptId(),
    ...extra,
  });
  return params.toString();
}

function renderLanguages() {
  els.languageSelect.innerHTML = "";
  for (const language of state.languages) {
    const option = document.createElement("option");
    option.value = language.code;
    option.textContent = language.label || language.name;
    els.languageSelect.appendChild(option);
  }
  els.languageSelect.value = state.selectedLanguageCode;
  els.targetHeader.textContent = `流畅${selectedLanguage().label || selectedLanguage().name}`;
}

function segmentText(value) {
  if (typeof value === "string") return value;
  return value?.translated_text || value?.source_text || "";
}

function renderSegments(container, segments, kind, emptyText) {
  container.innerHTML = "";
  if (!segments || !segments.length) {
    container.textContent = emptyText;
    container.classList.add("muted");
    return;
  }
  container.classList.remove("muted");
  segments.forEach((segment, index) => {
    const text = segmentText(segment);
    if (!text) return;
    const node = document.createElement("div");
    node.className = `segment ${kind}-segment`;
    node.dataset.index = String(index);
    node.textContent = text;
    container.appendChild(node);
  });
  if (!container.children.length) {
    container.textContent = emptyText;
    container.classList.add("muted");
  }
}

function upsertTranslationSegment(index, text) {
  let node = els.translationText.querySelector(`.segment[data-index="${index}"]`);
  if (!node) {
    node = document.createElement("div");
    node.className = "segment translation-segment";
    node.dataset.index = String(index);
    els.translationText.appendChild(node);
  }
  node.textContent = text;
  els.translationText.classList.remove("muted");
}

function focusSegment(index, origin) {
  document
    .querySelectorAll(".segment.active, .segment.counterpart-active")
    .forEach((node) => node.classList.remove("active", "counterpart-active"));

  const source = els.sourceText.querySelector(`.segment[data-index="${index}"]`);
  const translation = els.translationText.querySelector(`.segment[data-index="${index}"]`);

  if (source) source.classList.add("active");
  if (translation) translation.classList.add("active");

  const target = origin === "source" ? translation : source;
  const originNode = origin === "source" ? source : translation;
  if (originNode) {
    originNode.classList.add("active");
  }
  if (target) {
    target.classList.add("counterpart-active");
  }
  if (target) {
    target.scrollIntoView({ block: "center", behavior: "smooth" });
  }
}

function attachSegmentClicks(container, origin) {
  const handleSegmentPick = (event) => {
    const segment = event.target.closest(".segment");
    if (!segment || !container.contains(segment)) return;
    focusSegment(segment.dataset.index, origin);
  };
  container.addEventListener("click", handleSegmentPick);
  container.addEventListener("dblclick", handleSegmentPick);
}

function setStatus(message, type = "") {
  els.status.textContent = message || "";
  els.status.className = `status ${type}`.trim();
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || `请求失败：${response.status}`);
  }
  return data;
}

function formatMeta(chapter) {
  const translated = chapter.translation_status === "done" ? "已翻译" : "未翻译";
  return `${translated} · ${chapter.word_count} 词 · 约 ${chapter.token_estimate} tokens`;
}

function renderBooks() {
  if (!state.books.length) {
    els.bookList.className = "book-list empty";
    els.bookList.textContent = "还没有导入书籍";
    return;
  }
  els.bookList.className = "book-list";
  els.bookList.innerHTML = "";
  for (const book of state.books) {
    const button = document.createElement("button");
    button.className = `book-item ${book.id === state.selectedBookId ? "active" : ""}`;
    button.innerHTML = `
      <div class="item-title"></div>
      <div class="item-meta"></div>
    `;
    button.querySelector(".item-title").textContent = book.title;
    button.querySelector(".item-meta").textContent =
      `${book.file_type || "file"} · ${book.chapter_count || 0} 章 · ${book.total_words || 0} 词`;
    button.addEventListener("click", () => selectBook(book.id));
    els.bookList.appendChild(button);
  }
}

function renderChapters() {
  if (!state.selectedBookId) {
    els.chapterList.className = "chapter-list empty";
    els.chapterList.textContent = "请选择一本书";
    return;
  }
  if (!state.chapters.length) {
    els.chapterList.className = "chapter-list empty";
    els.chapterList.textContent = "没有解析到章节";
    return;
  }
  els.chapterList.className = "chapter-list";
  els.chapterList.innerHTML = "";
  for (const chapter of state.chapters) {
    const button = document.createElement("button");
    button.className = `chapter-item ${chapter.id === state.selectedChapterId ? "active" : ""}`;
    button.innerHTML = `
      <div class="item-title"></div>
      <div class="item-meta"></div>
    `;
    button.querySelector(".item-title").textContent =
      `${chapter.chapter_index}. ${chapter.title}`;
    button.querySelector(".item-meta").textContent = formatMeta(chapter);
    button.addEventListener("click", () => selectChapter(chapter.id));
    els.chapterList.appendChild(button);
  }
}

function renderChapter() {
  const chapter = state.selectedChapter;
  const book = state.books.find((item) => item.id === state.selectedBookId);
  els.bookTitle.textContent = book ? book.title : "未选择书籍";
  els.chapterTitle.textContent = chapter ? chapter.title : "导入 EPUB 后选择章节开始阅读";
  els.translateBtn.disabled = !chapter;
  els.retranslateBtn.disabled = !chapter;
  els.cancelTranslateBtn.disabled = !state.currentTranslationId;
  els.downloadChapterBtn.disabled = !chapter || chapter.translation?.status !== "done";
  els.downloadBookBtn.disabled = !state.selectedBookId;
  els.targetHeader.textContent = `流畅${selectedLanguage().label || selectedLanguage().name}`;

  if (!chapter) {
    els.sourceText.textContent = "请选择章节。";
    els.sourceText.classList.add("muted");
    els.translationText.textContent = "本章还没有翻译。";
    els.translationText.classList.add("muted");
    return;
  }

  renderSegments(els.sourceText, chapter.source_segments || [chapter.raw_text], "source", "请选择章节。");
  if (chapter.translation_segments?.length) {
    renderSegments(
      els.translationText,
      chapter.translation_segments,
      "translation",
      "本章还没有翻译。",
    );
  } else if (chapter.translation?.status === "done" && chapter.translation.translated_text) {
    renderSegments(
      els.translationText,
      chapter.translation.translated_text.split(/\n{2,}/),
      "translation",
      "本章还没有翻译。",
    );
  } else if (chapter.translation?.status === "failed") {
    els.translationText.textContent = `翻译失败：${chapter.translation.error_message || "未知错误"}`;
    els.translationText.classList.add("muted");
  } else {
    els.translationText.textContent = "本章还没有翻译。";
    els.translationText.classList.add("muted");
  }
}

async function loadBooks() {
  const data = await api("/api/books");
  state.books = data.books;
  renderBooks();
}

async function selectBook(bookId) {
  state.selectedBookId = bookId;
  state.selectedChapterId = null;
  state.selectedChapter = null;
  renderBooks();
  els.reparseBookBtn.disabled = false;
  els.deleteBookBtn.disabled = false;
  els.saveGlossaryBtn.disabled = false;
  renderChapter();
  loadGlossary().catch((error) => setStatus(error.message, "error"));
  setStatus("正在加载章节...", "busy");
  const data = await api(`/api/books/${bookId}/chapters?${targetQuery()}`);
  state.chapters = data.chapters;
  renderChapters();
  setStatus("");
}

async function loadGlossary() {
  if (!state.selectedBookId) {
    els.glossaryText.value = "";
    return;
  }
  const data = await api(`/api/books/${state.selectedBookId}/glossary`);
  els.glossaryText.value = data.text || "";
}

async function refreshChapters() {
  if (!state.selectedBookId) return;
  const data = await api(`/api/books/${state.selectedBookId}/chapters?${targetQuery()}`);
  state.chapters = data.chapters;
  renderChapters();
}

async function selectChapter(chapterId) {
  state.selectedChapterId = chapterId;
  renderChapters();
  setStatus("正在打开章节...", "busy");
  const data = await api(`/api/chapters/${chapterId}?${targetQuery()}`);
  state.selectedChapter = data.chapter;
  renderChapter();
  setStatus("");
}

async function importBook(file) {
  setStatus("正在导入文件并解析章节...", "busy");
  const response = await fetch("/api/books/import", {
    method: "POST",
    headers: {
      "Content-Type": file.type || "application/octet-stream",
      "X-Filename": encodeURIComponent(file.name),
      "X-Split-Mode": state.splitMode,
    },
    body: await file.arrayBuffer(),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || "导入失败");
  }
  await loadBooks();
  await selectBook(data.book.id);
  if (state.chapters.length) {
    await selectChapter(state.chapters[0].id);
  }
  setStatus(`已导入《${data.book.title}》，共 ${data.book.chapter_count} 章。`);
}

async function translateSelected(force = false) {
  if (!state.selectedChapterId) return;
  const endpoint = `/api/chapters/${state.selectedChapterId}/translate-stream?${targetQuery(
    force ? { force: "1" } : {},
  )}`;
  els.translateBtn.disabled = true;
  els.retranslateBtn.disabled = true;
  els.translationText.innerHTML = "";
  els.translationText.classList.remove("muted");
  setStatus(force ? "正在重新翻译本章..." : "正在翻译本章...", "busy");
  let wasCanceled = false;
  try {
    await new Promise((resolve, reject) => {
      const stream = new EventSource(endpoint);
      const chunks = [];
      let cachedSegments = null;
      let settled = false;

      function finish(callback, value) {
        if (settled) return;
        settled = true;
        stream.close();
        callback(value);
      }

      stream.addEventListener("start", (event) => {
        const data = JSON.parse(event.data);
        state.currentTranslationId = data.translation_id;
        els.cancelTranslateBtn.disabled = false;
        setStatus(`开始翻译，共 ${data.total_segments} 段...`, "busy");
      });

      stream.addEventListener("segment_start", (event) => {
        const data = JSON.parse(event.data);
        setStatus(`正在翻译第 ${data.index + 1} / ${data.total_segments} 段...`, "busy");
      });

      stream.addEventListener("segment", (event) => {
        const data = JSON.parse(event.data);
        chunks.push(data.text);
        upsertTranslationSegment(data.index, data.text);
        setStatus(`已完成第 ${data.index + 1} / ${data.total_segments} 段。`, "busy");
      });

      stream.addEventListener("cached", (event) => {
        const data = JSON.parse(event.data);
        cachedSegments = (data.translation.translated_text || "").split(/\n{2,}/);
        renderSegments(
          els.translationText,
          cachedSegments,
          "translation",
          "本章还没有翻译。",
        );
      });

      stream.addEventListener("done", (event) => {
        const data = JSON.parse(event.data);
        state.selectedChapter.translation = data.translation;
        if (data.translation?.translated_text) {
          const segments = chunks.length
            ? chunks
            : cachedSegments || data.translation.translated_text.split(/\n{2,}/);
          renderSegments(els.translationText, segments, "translation", "本章还没有翻译。");
        }
        finish(resolve, data);
      });

      stream.addEventListener("canceled", (event) => {
        const data = JSON.parse(event.data);
        wasCanceled = true;
        finish(resolve, data);
      });

      stream.addEventListener("error", (event) => {
        if (event.data) {
          const data = JSON.parse(event.data);
          finish(reject, new Error(data.message || "翻译失败"));
        } else {
          finish(reject, new Error("流式连接中断"));
        }
      });
    });
    await refreshChapters();
    els.downloadChapterBtn.disabled = false;
    setStatus(wasCanceled ? "翻译已取消。" : "本章翻译完成。");
  } finally {
    state.currentTranslationId = null;
    els.translateBtn.disabled = false;
    els.retranslateBtn.disabled = false;
    els.cancelTranslateBtn.disabled = true;
  }
}

els.fileInput.addEventListener("change", async (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  try {
    await importBook(file);
  } catch (error) {
    setStatus(error.message, "error");
  } finally {
    els.fileInput.value = "";
  }
});

els.splitModeSelect.addEventListener("change", () => {
  state.splitMode = els.splitModeSelect.value;
  localStorage.setItem("splitMode", state.splitMode);
  const label = els.splitModeSelect.options[els.splitModeSelect.selectedIndex].textContent;
  setStatus(`拆分方式已切换为：${label}`);
  if (state.promptId === "auto") {
    refreshChapters().catch((error) => setStatus(error.message, "error"));
    if (state.selectedChapterId) {
      selectChapter(state.selectedChapterId).catch((error) => setStatus(error.message, "error"));
    }
  }
});

els.promptSelect.addEventListener("change", () => {
  state.promptId = els.promptSelect.value;
  localStorage.setItem("promptId", state.promptId);
  const label = els.promptSelect.options[els.promptSelect.selectedIndex].textContent;
  setStatus(`翻译风格已切换为：${label}`);
  refreshChapters().catch((error) => setStatus(error.message, "error"));
  if (state.selectedChapterId) {
    selectChapter(state.selectedChapterId).catch((error) => setStatus(error.message, "error"));
  }
});

els.newPromptBtn.addEventListener("click", () => {
  showPromptEditor(
    {
      id: "",
      label: "",
      temperature: 0.3,
      description: "",
      system_prompt:
        "Translate the text into {target_language}. Preserve meaning, structure, and important terminology.",
      user_prompt_template:
        "Section: {chapter_title}\n\nTranslate the following text into {target_language}:\n\n{source_text}",
    },
    true,
  );
});

els.editPromptBtn.addEventListener("click", async () => {
  const promptId = effectivePromptId();
  try {
    const data = await api(`/api/prompts/${promptId}`);
    showPromptEditor(data.prompt, false);
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.closePromptEditorBtn.addEventListener("click", () => {
  els.promptEditor.classList.add("hidden");
});

els.savePromptBtn.addEventListener("click", async () => {
  const payload = promptEditorPayload();
  if (!payload.id || !payload.system_prompt || !payload.user_prompt_template) {
    setStatus("提示词 id、system_prompt 和 user_prompt_template 不能为空。", "error");
    return;
  }
  const isNew = !els.promptIdInput.disabled;
  try {
    const data = await api(isNew ? "/api/prompts" : `/api/prompts/${payload.id}`, {
      method: isNew ? "POST" : "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    await loadPrompts();
    state.promptId = data.prompt.id;
    localStorage.setItem("promptId", state.promptId);
    renderPrompts();
    els.promptEditor.classList.add("hidden");
    await refreshChapters();
    if (state.selectedChapterId) await selectChapter(state.selectedChapterId);
    setStatus(`提示词已保存：${data.prompt.label || data.prompt.id}`);
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.languageSelect.addEventListener("change", async () => {
  state.selectedLanguageCode = els.languageSelect.value;
  localStorage.setItem("selectedLanguageCode", state.selectedLanguageCode);
  renderLanguages();
  renderChapter();
  try {
    await refreshChapters();
    if (state.selectedChapterId) {
      await selectChapter(state.selectedChapterId);
    }
    setStatus(`目标语言已切换为${selectedLanguage().label || selectedLanguage().name}。`);
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.addLanguageBtn.addEventListener("click", async () => {
  const name = els.languageInput.value.trim();
  if (!name) return;
  const code = `custom-${Date.now()}`;
  state.languages.push({ code, name, label: name });
  state.selectedLanguageCode = code;
  localStorage.setItem("selectedLanguageCode", code);
  saveCustomLanguages();
  els.languageInput.value = "";
  renderLanguages();
  renderChapter();
  try {
    await refreshChapters();
    if (state.selectedChapterId) {
      await selectChapter(state.selectedChapterId);
    }
    setStatus(`已添加目标语言：${name}`);
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.languageInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    els.addLanguageBtn.click();
  }
});

els.translateBtn.addEventListener("click", async () => {
  try {
    await translateSelected(false);
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.retranslateBtn.addEventListener("click", async () => {
  try {
    await translateSelected(true);
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.cancelTranslateBtn.addEventListener("click", async () => {
  if (!state.currentTranslationId) return;
  try {
    await api(`/api/translations/${state.currentTranslationId}/cancel`, { method: "POST" });
    setStatus("已请求取消，当前段完成后会停止。", "busy");
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.saveGlossaryBtn.addEventListener("click", async () => {
  if (!state.selectedBookId) return;
  try {
    const data = await api(`/api/books/${state.selectedBookId}/glossary`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: els.glossaryText.value }),
    });
    setStatus(`术语表已保存，共 ${data.count} 条。`);
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.reparseBookBtn.addEventListener("click", async () => {
  if (!state.selectedBookId) return;
  const book = state.books.find((item) => item.id === state.selectedBookId);
  if (
    !confirm(
      `重新解析《${book?.title || "当前书籍"}》会删除该书当前章节、译文缓存和分段记录，然后按当前拆分方式重新导入。继续吗？`,
    )
  ) {
    return;
  }
  try {
    setStatus("正在重新解析当前书籍...", "busy");
    const data = await api(`/api/books/${state.selectedBookId}/reparse?split_mode=${encodeURIComponent(state.splitMode)}`, {
      method: "POST",
    });
    await selectBook(state.selectedBookId);
    setStatus(`重新解析完成，共 ${data.chapter_count} 章。`);
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.deleteBookBtn.addEventListener("click", async () => {
  if (!state.selectedBookId) return;
  const book = state.books.find((item) => item.id === state.selectedBookId);
  if (!confirm(`删除《${book?.title || "当前书籍"}》及其翻译缓存？`)) return;
  try {
    await api(`/api/books/${state.selectedBookId}`, { method: "DELETE" });
    state.selectedBookId = null;
    state.selectedChapterId = null;
    state.selectedChapter = null;
    state.chapters = [];
    els.glossaryText.value = "";
    els.reparseBookBtn.disabled = true;
    els.deleteBookBtn.disabled = true;
    els.saveGlossaryBtn.disabled = true;
    await loadBooks();
    renderChapters();
    renderChapter();
    setStatus("书籍已删除。");
  } catch (error) {
    setStatus(error.message, "error");
  }
});

els.downloadChapterBtn.addEventListener("click", () => {
  if (!state.selectedChapterId) return;
  const link = document.createElement("a");
  link.href = `/api/chapters/${state.selectedChapterId}/download?${targetQuery()}`;
  link.download = "";
  document.body.appendChild(link);
  link.click();
  link.remove();
});

els.downloadBookBtn.addEventListener("click", () => {
  if (!state.selectedBookId) return;
  const link = document.createElement("a");
  link.href = `/api/books/${state.selectedBookId}/download?${targetQuery()}`;
  link.download = "";
  document.body.appendChild(link);
  link.click();
  link.remove();
});

loadLanguages();
loadSplitMode();
renderLanguages();
loadPrompts().catch((error) => setStatus(error.message, "error"));
attachSegmentClicks(els.sourceText, "source");
attachSegmentClicks(els.translationText, "translation");
loadBooks().catch((error) => setStatus(error.message, "error"));
