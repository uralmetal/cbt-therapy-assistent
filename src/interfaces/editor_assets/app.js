const app = window.Telegram?.WebApp;
const form = document.querySelector("#card");
const statusLine = document.querySelector("#status");
const submit = document.querySelector("#submit");
const back = document.querySelector("#back");
const fields = [...form.querySelectorAll("textarea")];
const version = new URLSearchParams(location.search).get("v");
const endpoint = version ? "/editor/draft?version=" + encodeURIComponent(version) : null;

let initial = null;
let busy = false;

function values() {
  return Object.fromEntries(fields.map((field) => [field.name, field.value]));
}

function isDirty() {
  return initial !== null && JSON.stringify(values()) !== initial;
}

function setBusy(next) {
  busy = next;
  submit.disabled = next || initial === null;
  fields.forEach((field) => { field.disabled = next || initial === null; });
}

function messageFor(code) {
  if (code === 403) return "Откройте редактор кнопкой «Изменить» в чате с ботом.";
  if (code === 409) return "Карточка уже изменилась. Откройте редактор на последнем итоге.";
  if (code === 413 || code === 422) return "Сократите текст поля и попробуйте ещё раз.";
  return "Сервис временно недоступен. Попробуйте ещё раз.";
}

async function request(method, body) {
  return fetch(endpoint, {
    method,
    headers: {
      "X-Telegram-Init-Data": app.initData,
      "Content-Type": "application/json",
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
}

async function load() {
  if (!app?.initData || !endpoint) {
    statusLine.textContent = messageFor(403);
    return;
  }
  app.ready();
  app.expand();
  try {
    const response = await request("GET");
    if (!response.ok) {
      statusLine.textContent = messageFor(response.status);
      return;
    }
    const data = await response.json();
    fields.forEach((field) => { field.value = data.fields[field.name]; });
    initial = JSON.stringify(values());
    statusLine.textContent = "";
    setBusy(false);
  } catch {
    statusLine.textContent = messageFor(503);
  }
}

form.addEventListener("input", () => {
  if (isDirty()) app?.enableClosingConfirmation?.();
  else app?.disableClosingConfirmation?.();
});

back.addEventListener("click", () => {
  if (busy) return;
  if (isDirty() && !window.confirm("Выйти без применения правок?")) return;
  app?.disableClosingConfirmation?.();
  if (app) app.close();
  else history.back();
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy || initial === null) return;
  setBusy(true);
  statusLine.textContent = "Применяю правки…";
  try {
    const response = await request("POST", {fields: values()});
    if (!response.ok) {
      statusLine.textContent = messageFor(response.status);
      if (response.status === 403 || response.status === 409) initial = null;
      return;
    }
    const data = await response.json();
    app.disableClosingConfirmation?.();
    initial = null;
    if (data.delivered) app.close();
    else statusLine.textContent = "Правки применены. Вернитесь в чат и отправьте /start для показа итога.";
  } catch {
    statusLine.textContent = "Связь прервалась. Проверьте актуальную карточку в чате перед повтором.";
  } finally {
    setBusy(false);
  }
});

load();
