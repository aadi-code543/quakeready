// account.js - pages, accounts and saved rooms.
//
// QuakeReady is one web page with several "views" (sections with data-view).
// This file:
//   1. switches between views when you click a link, and updates the address
//      bar so the back button and bookmarks work (a tiny "router")
//   2. handles sign up, sign in, sign out and the account page
//   3. saves scanned rooms to your account and opens them again
//
// Switching views never reloads the page, so a scan you just did is still
// there after you go sign in and come back to save it.

const account = {
  user: null,          // { id, name, email, created } when signed in
  roomId: null,        // id of the saved room on screen (null = not saved yet)
  dirty: false,        // unsaved changes since the last save
  rooms: [],
};

// ------------------------------------------------------------ small helpers

async function api(method, url, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? "Please check the form." : data.detail;
    const err = new Error(detail || response.statusText);
    err.status = response.status;
    throw err;
  }
  return data;
}

let toastTimer = null;
function toast(text) {
  const box = $("toast");
  box.textContent = text;
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, 2600);
}

function initials(name) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";
}

function formatDate(seconds) {
  return new Date(seconds * 1000).toLocaleDateString(undefined,
    { month: "short", day: "numeric", year: "numeric" });
}

// Turns a <form> into { fieldName: value }.
function formValues(form) {
  return Object.fromEntries(new FormData(form).entries());
}

// Runs an async form handler, showing errors under the form and
// disabling the button while it works.
function handleForm(form, handler) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorBox = form.querySelector(".form-error");
    const submit = form.querySelector("button[type=submit]");
    errorBox.textContent = "";
    submit.disabled = true;
    try {
      await handler(formValues(form), form);
    } catch (err) {
      errorBox.textContent = err.message;
    } finally {
      submit.disabled = false;
    }
  });
}

// ------------------------------------------------------------ router

const VIEW_FOR_PATH = {
  "/": "home", "/scan": "scan", "/rooms": "rooms", "/account": "account",
  "/signin": "signin", "/signup": "signup", "/how-it-works": "how-it-works",
};
const NEEDS_ACCOUNT = new Set(["account"]);
const SIGNED_OUT_ONLY = new Set(["signin", "signup"]);

// Where to go after signing in (e.g. back to the scan you wanted to save).
let afterSignIn = "/rooms";

function go(path, { replace = false } = {}) {
  if (replace) history.replaceState({}, "", path);
  else if (location.pathname !== path) history.pushState({}, "", path);
  showView();
}

function showView() {
  let view = VIEW_FOR_PATH[location.pathname] || "home";
  if (NEEDS_ACCOUNT.has(view) && !account.user) {
    afterSignIn = location.pathname;
    history.replaceState({}, "", "/signin");
    view = "signin";
  }
  if (SIGNED_OUT_ONLY.has(view) && account.user) {
    history.replaceState({}, "", "/account");
    view = "account";
  }
  for (const section of document.querySelectorAll("[data-view]")) {
    section.hidden = section.dataset.view !== view;
  }
  for (const link of document.querySelectorAll("[data-nav]")) {
    link.classList.toggle("active", link.dataset.nav === view);
  }
  const titles = { home: "", scan: "Scan a room", rooms: "My rooms", account: "Account",
    signin: "Sign in", signup: "Create account", "how-it-works": "How it works" };
  document.title = titles[view] ? `${titles[view]} · QuakeReady` : "QuakeReady";

  if (view === "rooms") loadRooms();
  if (view === "account") renderAccount();
  // Drawing needs the canvas to be visible, so redraw when the scan view returns.
  if (view === "scan" && state.result) draw();
  window.scrollTo(0, 0);
}

// Any <a data-link> switches views in place instead of loading a new page.
document.addEventListener("click", (event) => {
  const link = event.target.closest("a[data-link]");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
  event.preventDefault();
  if (link.hasAttribute("data-new-scan")) startNewScan();
  go(link.getAttribute("href"));
});
window.addEventListener("popstate", showView);

// ------------------------------------------------------------ signed-in state

function setUser(user) {
  account.user = user;
  const signedIn = Boolean(user);
  $("nav-signin").hidden = signedIn;
  $("nav-signup").hidden = signedIn;
  $("nav-user").hidden = !signedIn;
  for (const el of document.querySelectorAll("[data-signed-in]")) el.hidden = !signedIn;
  for (const el of document.querySelectorAll("[data-signed-out]")) el.hidden = signedIn;
  if (user) {
    $("nav-avatar").textContent = initials(user.name);
    $("nav-name").textContent = user.name.split(" ")[0];
  }
  updateSaveBar();
}

function renderAccount() {
  const user = account.user;
  if (!user) return;
  $("account-avatar").textContent = initials(user.name);
  $("account-name").textContent = user.name;
  $("account-email").textContent = user.email;
  $("account-since").textContent = formatDate(user.created);
  $("name-form").elements.name.value = user.name;
}

function signedIn(user) {
  setUser(user);
  const next = afterSignIn;
  afterSignIn = "/rooms";
  go(next, { replace: true });
  toast(`Signed in as ${user.name}`);
}

handleForm($("signin-form"), async (values, form) => {
  const { user } = await api("POST", "/api/auth/signin", values);
  form.reset();
  signedIn(user);
});

handleForm($("signup-form"), async (values, form) => {
  const { user } = await api("POST", "/api/auth/signup", values);
  form.reset();
  signedIn(user);
});

handleForm($("name-form"), async (values) => {
  const { user } = await api("PATCH", "/api/auth/me", { name: values.name });
  setUser(user);
  renderAccount();
  toast("Name saved");
});

handleForm($("password-form"), async (values, form) => {
  await api("PATCH", "/api/auth/me", values);
  form.reset();
  toast("Password changed");
});

handleForm($("delete-form"), async (values, form) => {
  await api("DELETE", "/api/auth/me", values);
  form.reset();
  setUser(null);
  account.roomId = null;
  go("/", { replace: true });
  toast("Your account was deleted");
});

$("signout-btn").addEventListener("click", async () => {
  await api("POST", "/api/auth/signout").catch(() => {});
  setUser(null);
  account.roomId = null;
  account.rooms = [];
  updateSaveBar();
  go("/");
  toast("Signed out");
});

// ------------------------------------------------------------ saving rooms

// app.js calls this after every new scan.
function roomScanned() {
  account.roomId = null;
  account.dirty = true;
  $("room-name").value = "";
  setScanHeading(null);
  updateSaveBar();
}

// app.js calls this after an edit (strapped it, new size, new budget...).
function roomChanged() {
  account.dirty = true;
  updateSaveBar();
}

function setScanHeading(roomName) {
  $("scan-title").textContent = roomName || "Scan a room";
  $("scan-subtitle").textContent = roomName
    ? "A saved room. Mark things as strapped as you fix them, then save."
    : "Upload a photo, tell us about your home, and see what could fall.";
  $("new-scan-btn").hidden = !roomName;
  // An opened room already has its photo, so tuck the upload form away.
  $("setup").hidden = Boolean(roomName);
}

function updateSaveBar() {
  const button = $("save-btn");
  const status = $("save-status");
  if (!account.user) {
    button.textContent = "Sign in to save";
    status.textContent = "Save rooms to your account and track your fixes over time.";
    return;
  }
  button.textContent = account.roomId ? "Save changes" : "Save to my rooms";
  button.disabled = Boolean(account.roomId) && !account.dirty;
  status.textContent = account.roomId
    ? (account.dirty ? "You have unsaved changes." : "Saved to your account.")
    : "";
}

// A small picture of the room for the "My rooms" list.
function thumbnail() {
  const img = state.image;
  if (!img) return "";
  const canvas = document.createElement("canvas");
  canvas.width = 360;
  canvas.height = Math.round(360 * img.naturalHeight / img.naturalWidth);
  canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", 0.7);
}

async function saveRoom() {
  if (!state.result) return;
  if (!account.user) {
    afterSignIn = "/scan";   // come back here to save after signing in
    go("/signin");
    return;
  }
  const name = $("room-name").value.trim() || "My room";
  $("room-name").value = name;
  const body = {
    name,
    score: state.result.room_score,
    thumbnail: thumbnail(),
    data: { result: state.result, address: $("address").value },
  };
  $("save-btn").disabled = true;
  try {
    const room = account.roomId
      ? await api("PUT", `/api/rooms/${account.roomId}`, body)
      : await api("POST", "/api/rooms", body);
    account.roomId = room.id;
    account.dirty = false;
    setScanHeading(room.name);
    toast("Saved to My rooms");
  } catch (err) {
    $("save-status").textContent = "Couldn't save: " + err.message;
  } finally {
    $("save-btn").disabled = false;
    updateSaveBar();
  }
}

async function openRoom(id) {
  toast("Opening room...");
  const room = await api("GET", `/api/rooms/${id}`);
  const { result, address } = room.data;
  [state.image, state.background] = await Promise.all([
    loadImage(result.image), loadImage(result.background)]);
  state.selectedId = null;
  state.shaken = false;

  // Put the room's settings back into the form controls.
  $("address").value = address || "";
  $("total-floors").value = String(result.total_floors || 1);
  updateFloorOptions();
  $("floor").value = String(result.floor || 1);
  $("scenario").value = result.scenario || "design";
  $("quake-type").value = result.quake_type || "cascadia";
  $("budget").value = result.budget ?? 25;

  account.roomId = room.id;
  account.dirty = false;
  $("room-name").value = room.name;
  setScanHeading(room.name);
  $("results").hidden = false;
  go("/scan");
  showResult(result);
  updateSaveBar();
}

// "New scan": clear the screen for a fresh photo.
function startNewScan() {
  account.roomId = null;
  account.dirty = false;
  state.result = null;
  $("results").hidden = true;
  $("room-name").value = "";
  setScanHeading(null);
  setStatus("");
  updateSaveBar();
}

$("save-btn").addEventListener("click", saveRoom);
$("room-name").addEventListener("input", () => { if (account.roomId) roomChanged(); });
$("new-scan-btn").addEventListener("click", () => { startNewScan(); window.scrollTo(0, 0); });

// ------------------------------------------------------------ "My rooms" page

async function loadRooms() {
  const signedOut = !account.user;
  $("rooms-signed-out").hidden = !signedOut;
  $("rooms-summary").textContent = signedOut ? "" : "Rooms you've scanned and saved.";
  $("rooms-stats").hidden = true;
  $("rooms-empty").hidden = true;
  $("room-grid").innerHTML = "";
  if (signedOut) return;
  try {
    account.rooms = (await api("GET", "/api/rooms")).rooms;
  } catch (err) {
    if (err.status === 401) { setUser(null); loadRooms(); }
    return;
  }
  renderRooms();
}

function scoreClass(score) {
  return score >= 80 ? "good" : score >= 50 ? "ok" : "bad";
}

function renderRooms() {
  const rooms = account.rooms;
  $("rooms-empty").hidden = rooms.length > 0;
  $("rooms-stats").hidden = rooms.length === 0;
  if (rooms.length) {
    const scored = rooms.filter((r) => r.score !== null);
    $("stat-rooms").textContent = rooms.length;
    $("stat-avg").textContent = scored.length
      ? Math.round(scored.reduce((sum, r) => sum + r.score, 0) / scored.length) : "--";
    $("stat-fixes").textContent = rooms.reduce((sum, r) => sum + (r.secured || 0), 0);
  }
  const grid = $("room-grid");
  grid.innerHTML = "";
  for (const room of rooms) grid.appendChild(roomCard(room));
}

function roomCard(room) {
  const card = document.createElement("article");
  card.className = "room-card card";
  card.innerHTML = `
    <button type="button" class="room-thumb"><img alt=""><span class="room-score"></span></button>
    <div class="room-body">
      <h3></h3>
      <p class="muted room-date"></p>
      <div class="room-actions">
        <button type="button" class="primary small" data-act="open">Open</button>
        <button type="button" class="small" data-act="rename">Rename</button>
        <button type="button" class="small" data-act="delete">Delete</button>
      </div>
      <form class="rename-form" hidden>
        <input type="text" maxlength="80" aria-label="New name">
        <button type="submit" class="primary small">Save</button>
      </form>
    </div>`;
  const img = card.querySelector("img");
  if (room.thumbnail) img.src = room.thumbnail; else img.remove();
  const badge = card.querySelector(".room-score");
  badge.textContent = room.score ?? "--";
  badge.classList.add(scoreClass(room.score ?? 0));
  card.querySelector("h3").textContent = room.name;
  card.querySelector(".room-date").textContent =
    room.updated !== room.created ? `Updated ${formatDate(room.updated)}` : `Saved ${formatDate(room.created)}`;

  const open = () => openRoom(room.id).catch((err) => toast("Couldn't open: " + err.message));
  card.querySelector(".room-thumb").addEventListener("click", open);
  card.querySelector("[data-act=open]").addEventListener("click", open);

  const renameForm = card.querySelector(".rename-form");
  card.querySelector("[data-act=rename]").addEventListener("click", () => {
    renameForm.hidden = !renameForm.hidden;
    renameForm.querySelector("input").value = room.name;
    renameForm.querySelector("input").focus();
  });
  renameForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const updated = await api("PATCH", `/api/rooms/${room.id}`,
      { name: renameForm.querySelector("input").value });
    Object.assign(room, updated);
    renderRooms();
  });

  // Deleting asks "are you sure?" by changing the button instead of a pop-up.
  const del = card.querySelector("[data-act=delete]");
  del.addEventListener("click", async () => {
    if (!del.classList.contains("confirm")) {
      del.classList.add("confirm");
      del.textContent = "Click again to delete";
      setTimeout(() => { del.classList.remove("confirm"); del.textContent = "Delete"; }, 4000);
      return;
    }
    await api("DELETE", `/api/rooms/${room.id}`);
    if (account.roomId === room.id) account.roomId = null;
    account.rooms = account.rooms.filter((r) => r.id !== room.id);
    renderRooms();
    toast("Room deleted");
  });
  return card;
}

// ------------------------------------------------------------ start up

(async function start() {
  try {
    const { user } = await api("GET", "/api/auth/me");
    setUser(user);
  } catch {
    setUser(null);
  }
  showView();
})();
