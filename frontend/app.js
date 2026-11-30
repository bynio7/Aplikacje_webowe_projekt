const $ = (selector) => document.querySelector(selector);
// sessionStorage: osobny gracz w każdej karcie, sesja przeżywa odświeżenie
let token = sessionStorage.getItem("token");
let adminForm = false;
let me = null;
let clockOffset = 0; // czas serwera - czas przeglądarki (s)
let latestRequest = 0;

async function api(path, body, method = body ? "POST" : "GET") {
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, { method, headers, body: body && JSON.stringify(body) });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "Nieprawidłowe dane");
  }
  return data;
}

// Wspólna obsługa formularzy: blokada podwójnego wysłania + komunikat błędu
function onSubmit(form, action) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter ?? form.querySelector("button");
    const error = form.querySelector(".error");
    error.textContent = "";
    button.disabled = true;
    try {
      await action(Object.fromEntries(new FormData(form)));
      await refresh();
    } catch (e) {
      error.textContent = e.message;
    } finally {
      button.disabled = false;
    }
  });
}

function setToken(value) {
  token = value;
  if (value) sessionStorage.setItem("token", value);
  else sessionStorage.removeItem("token");
}

// Treści od użytkowników wstawiamy tylko przez textContent (ochrona przed XSS)
function element(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

function renderAccount() {
  $("#view-guest").hidden = !!me || adminForm;
  $("#view-admin-login").hidden = !!me || !adminForm;
  $("#view-player").hidden = !me || me.admin;
  $("#view-admin").hidden = !me?.admin;
  $("#chat-form input").disabled = $("#chat-form button").disabled = !me;
  $("#chat-form input").placeholder = me ? "Wiadomość..." : "Zaloguj się, aby pisać";
  if (!me || me.admin) return;
  $("#player-nick").textContent = me.nick;
  $("#points").textContent = me.points;
  $("#empty-inventory").hidden = me.inventory.length > 0;
  $("#inventory").replaceChildren(
    ...me.inventory.map((s) => element("li", `Akcja specjalna #${s.id} (kupiona za ${s.price} pkt)`)));
}

function renderMessages(messages) {
  const list = $("#messages");
  const last = String(messages.at(-1)?.id ?? "");
  if (list.dataset.last === last) return;
  const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 30;
  list.dataset.last = last;
  list.replaceChildren(...messages.map((m) => {
    const li = element("li", "");
    li.append(element("strong", `${m.nick}: `), m.text);
    return li;
  }));
  if (atBottom) list.scrollTop = list.scrollHeight;
}

function createAuction(id) {
  const card = element("div", "");
  card.className = "auction";
  card.dataset.id = id;
  card.innerHTML = `
    <h3></h3>
    <p class="price"></p>
    <p class="time"></p>
    <form>
      <input name="amount" type="number" step="1" required aria-label="Twoja oferta">
      <button>Licytuj</button>
      <p class="error" role="alert"></p>
    </form>`;
  card.querySelector("h3").textContent = `Akcja specjalna #${id}`;
  onSubmit(card.querySelector("form"), async ({ amount }) => {
    await api(`/api/auctions/${id}/bid`, { amount: Number(amount) });
    card.querySelector("input").value = "";
  });
  return card;
}

// Karty aktualizujemy w miejscu, żeby odświeżanie nie kasowało wpisanej kwoty ani fokusu
function renderAuctions(auctions) {
  const container = $("#auctions");
  const cards = new Map([...container.children].map((c) => [Number(c.dataset.id), c]));
  for (const a of auctions) {
    let card = cards.get(a.id);
    if (!card) container.append((card = createAuction(a.id)));
    cards.delete(a.id);
    const leading = me && !me.admin && a.leader === me.nick;
    const minimum = a.price === null ? a.start_price : a.price + 1;
    card.dataset.ends = a.ends_at;
    card.querySelector(".price").textContent = a.price === null
      ? `Cena wywoławcza: ${a.start_price} pkt`
      : `Aktualna oferta: ${a.price} pkt (${leading ? "prowadzisz" : a.leader})`;
    const input = card.querySelector("input");
    input.min = minimum;
    input.placeholder = `min. ${minimum}`;
    card.querySelector("form").hidden = !me || me.admin || leading;
  }
  cards.forEach((card) => card.remove());
  $("#no-auctions").hidden = auctions.length > 0;
  tick();
}

function tick() {
  const now = Date.now() / 1000 + clockOffset;
  for (const card of $("#auctions").children) {
    const left = Math.max(0, Math.ceil(card.dataset.ends - now));
    const h = Math.floor(left / 3600);
    const m = String(Math.floor(left / 60) % 60).padStart(2, "0");
    const s = String(left % 60).padStart(2, "0");
    card.querySelector(".time").textContent = `Do końca: ${h ? h + ":" : ""}${m}:${s}`;
  }
}

async function refresh() {
  const request = ++latestRequest;
  try {
    const state = await api("/api/state");
    if (request !== latestRequest) return; // przyszła starsza odpowiedź
    clockOffset = state.now - Date.now() / 1000;
    me = state.me;
    if (!me && token) setToken(null);
    renderAccount();
    renderMessages(state.messages);
    renderAuctions(state.auctions);
    $("#connection").textContent = "";
  } catch {
    $("#connection").textContent = "Brak połączenia z serwerem.";
  }
}

async function authenticate(path, data, form) {
  setToken((await api(path, data)).token);
  adminForm = false;
  form.reset();
}

for (const [selector, path] of [
  ["#login-form", "/api/login"],
  ["#admin-login-form", "/api/admin/login"],
  ["#register-form", "/api/register"],
]) {
  const form = $(selector);
  onSubmit(form, async (data) => {
    await authenticate(path, data, form);
    $("#register-dialog").close();
  });
}

onSubmit($("#chat-form"), async (data) => {
  await api("/api/chat", data);
  $("#chat-form").reset();
});

onSubmit($("#auction-form"), async (data) => {
  const body = Object.fromEntries(Object.entries(data).map(([k, v]) => [k, Number(v)]));
  const { ids } = await api("/api/admin/auctions", body);
  $("#auction-result").textContent = `Wystawiono: ${ids.map((i) => "#" + i).join(", ")}`;
});

for (const button of document.querySelectorAll(".logout")) {
  button.addEventListener("click", async () => {
    await api("/api/logout", null, "POST").catch(() => {});
    setToken(null);
    $("#auction-result").textContent = "";
    await refresh();
  });
}

$("#open-register").addEventListener("click", () => $("#register-dialog").showModal());
$("#close-register").addEventListener("click", () => $("#register-dialog").close());
$("#register-dialog").addEventListener("close", () => {
  $("#register-form").reset();
  $("#register-form .error").textContent = "";
});
$("#show-admin").addEventListener("click", () => { adminForm = true; renderAccount(); });
$("#hide-admin").addEventListener("click", () => { adminForm = false; renderAccount(); });

for (const tab of ["chat", "rules"]) {
  $(`#tab-${tab}`).addEventListener("click", () => {
    for (const other of ["chat", "rules"]) {
      $(`#${other}`).hidden = other !== tab;
      $(`#tab-${other}`).setAttribute("aria-pressed", other === tab);
    }
  });
}

async function poll() {
  await refresh();
  setTimeout(poll, 2000);
}
setInterval(tick, 1000);
poll();
