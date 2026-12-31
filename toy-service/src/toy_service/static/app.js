const state = {
  limit: 5,
  offset: 0,
  total: 0,
  items: [],
  paginated: false,
  loading: false,
};

const elements = {
  list: document.querySelector("#taskList"),
  notice: document.querySelector("#paginationNotice"),
  summary: document.querySelector("#pageSummary"),
  pageSize: document.querySelector("#pageSize"),
  previous: document.querySelector("#prevButton"),
  next: document.querySelector("#nextButton"),
  refresh: document.querySelector("#refreshButton"),
  form: document.querySelector("#taskForm"),
  formStatus: document.querySelector("#formStatus"),
  title: document.querySelector("#titleInput"),
  body: document.querySelector("#bodyInput"),
  seed: document.querySelector("#seedButton"),
};

async function request(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status} ${detail.slice(0, 160)}`);
  }
  if (response.status === 204) return null;
  return response.json();
}

function setBusy(busy) {
  state.loading = busy;
  elements.refresh.disabled = busy;
  elements.pageSize.disabled = busy || !state.paginated;
  elements.previous.disabled = busy || !state.paginated || state.offset <= 0;
  elements.next.disabled =
    busy || !state.paginated || state.offset + state.items.length >= state.total;
}

function makeTaskCard(task) {
  const card = document.createElement("article");
  card.className = `task-card${task.completed ? " is-complete" : ""}`;

  const dot = document.createElement("span");
  dot.className = "task-dot";
  dot.setAttribute("aria-hidden", "true");

  const copy = document.createElement("div");
  const title = document.createElement("h3");
  title.textContent = task.title;
  const body = document.createElement("p");
  body.textContent = task.body;
  copy.append(title, body);

  const status = document.createElement("span");
  status.className = "task-state";
  status.textContent = task.completed ? "completed" : "open";

  card.append(dot, copy, status);
  return card;
}

function render() {
  elements.list.replaceChildren();
  if (state.items.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = state.total === 0 ? "还没有任务，先创建一条或生成演示数据。" : "这一页没有任务。";
    elements.list.append(empty);
  } else {
    elements.list.append(...state.items.map(makeTaskCard));
  }

  if (state.paginated) {
    const start = state.total === 0 ? 0 : state.offset + 1;
    const end = Math.min(state.offset + state.items.length, state.total);
    elements.notice.className = "notice is-paginated";
    elements.notice.textContent = "API 已返回分页元信息，当前使用服务端 limit / offset 翻页。";
    elements.summary.textContent = `${start}–${end} / 共 ${state.total} 条`;
  } else {
    elements.notice.className = "notice";
    elements.notice.textContent = "API 尚未提供分页元信息；当前显示完整列表，翻页控制保持禁用。";
    elements.summary.textContent = `完整列表 · ${state.total} 条`;
  }
  setBusy(false);
}

async function loadTasks() {
  setBusy(true);
  const loading = document.createElement("div");
  loading.className = "loading-state";
  loading.textContent = "正在读取任务…";
  elements.list.replaceChildren(loading);
  try {
    const payload = await request(`/tasks?limit=${state.limit}&offset=${state.offset}`);
    if (Array.isArray(payload)) {
      state.paginated = false;
      state.offset = 0;
      state.items = payload;
      state.total = payload.length;
    } else if (payload && Array.isArray(payload.items) && payload.meta) {
      state.paginated = true;
      state.items = payload.items;
      state.total = Number(payload.meta.total || 0);
      state.offset = Number(payload.meta.offset || 0);
      state.limit = Number(payload.meta.limit || state.limit);
      elements.pageSize.value = String(state.limit);
    } else {
      throw new Error("任务接口返回了未知结构");
    }
    render();
  } catch (error) {
    state.items = [];
    elements.notice.className = "notice is-error";
    elements.notice.textContent = `读取失败：${error.message}`;
    elements.list.replaceChildren();
    setBusy(false);
  }
}

elements.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = elements.form.querySelector('button[type="submit"]');
  submit.disabled = true;
  elements.formStatus.textContent = "正在创建…";
  try {
    await request("/tasks", {
      method: "POST",
      body: JSON.stringify({
        title: elements.title.value.trim(),
        body: elements.body.value.trim(),
        completed: false,
      }),
    });
    elements.form.reset();
    state.offset = 0;
    elements.formStatus.textContent = "已创建";
    await loadTasks();
  } catch (error) {
    elements.formStatus.textContent = `创建失败：${error.message}`;
  } finally {
    submit.disabled = false;
  }
});

elements.seed.addEventListener("click", async () => {
  elements.seed.disabled = true;
  elements.formStatus.textContent = "正在生成演示数据…";
  try {
    for (let index = 1; index <= 12; index += 1) {
      await request("/tasks", {
        method: "POST",
        body: JSON.stringify({
          title: `演示任务 ${String(index).padStart(2, "0")}`,
          body: `用于验证当前 API 列表与分页行为的第 ${index} 条记录。`,
          completed: index % 4 === 0,
        }),
      });
    }
    state.offset = 0;
    elements.formStatus.textContent = "已生成 12 条数据";
    await loadTasks();
  } catch (error) {
    elements.formStatus.textContent = `生成失败：${error.message}`;
  } finally {
    elements.seed.disabled = false;
  }
});

elements.refresh.addEventListener("click", loadTasks);
elements.pageSize.addEventListener("change", () => {
  state.limit = Number(elements.pageSize.value);
  state.offset = 0;
  loadTasks();
});
elements.previous.addEventListener("click", () => {
  state.offset = Math.max(0, state.offset - state.limit);
  loadTasks();
});
elements.next.addEventListener("click", () => {
  if (state.offset + state.items.length < state.total) {
    state.offset += state.limit;
    loadTasks();
  }
});

loadTasks();
