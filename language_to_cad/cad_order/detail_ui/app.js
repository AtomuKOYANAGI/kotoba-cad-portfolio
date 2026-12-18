import {comparison} from "./viewer.js";

const $ = (id) => document.getElementById(id);
const commands = [...document.querySelectorAll("[data-message]")];
const conversation = $("conversation");
const message = $("message");
const pose = $("pose");
const part = $("part");
const roles = {user: "あなた", assistant: "Groq", confirm: "確認"};
let viewer;
let graphicsError;
try {
  viewer = comparison([$("before"), $("after")]);
} catch (error) {
  graphicsError = error.message;
}
let state = {};
let meshVersion = 0;
let geometry = {};
let renderedMessages = 0;
let sending = false;
let closed = false;
let shownChanges = null;

function showNotice(text) {
  $("notice").textContent = text;
  $("notice").hidden = !text;
}

async function post(path, data) {
  return fetch("./" + path, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(data),
  });
}

function renderControls() {
  const ready = !sending && state.phase === "ready";
  for (const control of [message, $("send"), ...commands]) control.disabled = !ready;
  $("confirm").hidden = !ready || !state.confirmation;
  $("approve").textContent = state.confirmation === "quit" ? "はい、確認を終了"
    : state.saves_dwg ? "はい、変更を反映" : "はい、案を確定";
  $("round-actions").hidden = state.phase !== "done";
  $("resume").hidden = !state.can_resume;
  $("resume").disabled = $("close").disabled = sending;
}

async function send(text, clear = false) {
  if (sending || state.phase !== "ready" || !text.trim()) return;
  sending = true;
  renderControls();
  showNotice("");
  try {
    const response = await post("input", {text, turn: state.turn});
    if (!response.ok) throw new Error(response.status === 409
      ? "画面が更新されました。表示を確認してから送信してください。"
      : "メッセージを送れませんでした。");
    state.phase = "working";
    if (clear) message.value = "";
  } catch (error) {
    showNotice(error.message);
  } finally {
    sending = false;
    renderControls();
  }
}

function renderMessages(messages) {
  if (renderedMessages === messages.length) return;
  const wasNearBottom = conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight < 75;
  for (const item of messages.slice(renderedMessages)) {
    const li = document.createElement("li");
    li.className = item.role;
    li.textContent = roles[item.role] ? roles[item.role] + " › " + item.text : item.text;
    conversation.append(li);
  }
  renderedMessages = messages.length;
  if (wasNearBottom) conversation.scrollTop = conversation.scrollHeight;
}

function populate(select, options, previous) {
  select.replaceChildren(...options.map(([value, label]) => new Option(label, value)));
  if (options.some(([value]) => value === previous)) select.value = previous;
}

function renderView() {
  const key = pose.value;
  const before = geometry.before?.[key];
  const after = geometry.after?.[key];
  const updated = new Map((after?.parts ?? []).map((item) => [item.id, item]));
  const options = (before?.parts ?? []).map((item) => [item.id,
    updated.has(item.id) && updated.get(item.id).ref !== item.ref ? item.id + " · 変更" : item.id]);
  populate(part, [["", "全体"], ...options], part.value);
  part.disabled = !options.length;
  const visible = (model) => viewer && model && (model.parts.length > 0 || model.lines.length > 0);
  $("before-empty").hidden = Boolean(visible(before));
  $("after-empty").hidden = Boolean(visible(after));
  $("before-empty").textContent = "表示できる形状がありません";
  $("after-empty").textContent = state.preview_error || graphicsError ? "変更案の3D表示を利用できません"
    : state.revision ? "この案に表示できる3D形状がありません" : "詳細化レビューを実行中";
  viewer?.setModels(before, after, part.value);
}

function renderGeometry() {
  const names = Object.keys(geometry.before ?? {});
  const labels = {initial: "初期配置", pick: "ピック位置", place: "プレース位置"};
  populate(pose, names.map((key) => [key, labels[key] ?? key]), pose.value);
  $("pose-label").hidden = names.length < 2;
  renderView();
}

function renderChanges(changes) {
  $("no-changes").textContent = state.revision ? "この案の反映候補はありません。" : "レビューが終わると、ここに変更内容が表示されます。";
  const signature = JSON.stringify(changes);
  if (signature === shownChanges) return;
  shownChanges = signature;
  $("count").textContent = changes.length + " 件";
  $("no-changes").hidden = changes.length > 0;
  $("changes").replaceChildren(...changes.map((change) => {
    const li = document.createElement("li");
    const label = document.createElement("strong");
    const meta = document.createElement("p");
    label.textContent = change.feature + " · " + change.id.replace(/^(?:part|interface):/, "");
    meta.className = "change-meta";
    const values = change.parameters;
    meta.textContent = values.diameter_mm && values.centers_mm
      ? `⌀ ${values.diameter_mm} mm × ${values.centers_mm.length} か所 · ` + JSON.stringify(values.centers_mm)
      : JSON.stringify(values);
    li.append(label, meta);
    if (change.source === "geometry_mount_preview") {
      const note = document.createElement("p");
      note.className = "quiet";
      note.textContent = change.reason;
      li.append(note);
    }
    return li;
  }));
}

function renderResult(result) {
  const panel = $("result");
  panel.hidden = !result;
  if (!result || panel.dataset.result === JSON.stringify(result)) return;
  panel.dataset.result = JSON.stringify(result);
  const exportResult = result.dwg_export;
  const label = exportResult?.status === "saved" ? "DWGに保存しました"
    : result.error || exportResult?.status === "export_failed" ? "処理に失敗しました"
    : exportResult?.status === "skipped" ? "DWGを更新せず終了しました" : "レビューが完了しました";
  const lines = [label, result.error, exportResult?.error, result.display_error,
    ...Object.values(exportResult?.files ?? {}),
    result.report ? "レポート · " + result.report : "",
    result.backup?.dwg ? "復元用DWG · " + result.backup.dwg : "",
    result.close_dwg_before_next_save ? "次に反映する前に、AutoCADでこの図面を閉じてください。" : "",
  ].filter(Boolean);
  panel.replaceChildren(...lines.map((line, index) => {
    const p = document.createElement("p");
    if (index === 0) {
      const strong = document.createElement("strong");
      strong.textContent = line;
      p.append(strong);
    } else {
      p.className = "file-path";
      p.textContent = line;
    }
    return p;
  }));
}

function renderState() {
  const status = $("status");
  status.dataset.phase = state.phase;
  const labels = {working: "処理中", ready: "入力待ち", done: "終了"};
  status.textContent = state.result?.dwg_export?.status === "saved" ? "DWG保存済み"
    : state.confirmation === "finish" ? (state.saves_dwg ? "保存確認待ち" : "確定の確認待ち")
      : labels[state.phase] ?? "準備中";
  $("source").textContent = state.source ?? "";
  $("source").title = state.source ?? "";
  $("basis").textContent = state.rebuilding ? "更新前は指定レポートから再構築した形状です。"
    : "現在の作図データを表示";
  $("revision").textContent = state.revision ? `第 ${state.revision} 版` : "確認前";
  const error = state.preview_error ?? graphicsError;
  $("preview-error").textContent = error ?? "";
  $("preview-error").hidden = !error;
  renderMessages(state.messages);
  renderChanges(state.changes ?? []);
  renderResult(state.result);
  renderControls();
}

async function poll() {
  if (closed) return;
  try {
    const response = await fetch("./state");
    if (!response.ok) throw new Error("ローカル画面との接続が切れました。");
    state = await response.json();
    if (state.mesh_version !== meshVersion) {
      const meshResponse = await fetch("./mesh");
      if (!meshResponse.ok) throw new Error("3D形状を取得できませんでした。");
      const mesh = await meshResponse.json();
      if (mesh.version === state.mesh_version) {
        geometry = mesh;
        meshVersion = mesh.version;
        renderGeometry();
      } else {
        state.phase = "working";
      }
    }
    renderState();
  } catch (error) {
    $("status").dataset.phase = "error";
    $("status").textContent = "接続を再確認中";
    state.phase = "working";
    renderControls();
  }
  if (!closed) setTimeout(poll, 450);
}

$("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  void send(message.value, true);
});
message.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    void send(message.value, true);
  }
});
for (const command of commands) command.addEventListener("click", () => void send(command.dataset.message));
$("approve").addEventListener("click", () => void send("はい"));
$("decline").addEventListener("click", () => void send("いいえ"));
async function endRound(resume) {
  if (sending || state.phase !== "done") return;
  sending = true;
  renderControls();
  showNotice("");
  try {
    const response = await post(resume ? "resume" : "close", {turn: state.turn});
    if (!response.ok) throw new Error(resume ? "詳細化を再開できませんでした。" : "ローカル画面を閉じられませんでした。");
    if (resume) {
      if (state.phase === "done") state.phase = "working";
    } else {
      closed = true;
      state.phase = "closed";
      $("status").textContent = "ローカル画面を終了";
    }
  } catch (error) {
    showNotice(error.message);
  } finally {
    sending = false;
    renderControls();
  }
}
$("resume").addEventListener("click", () => void endRound(true));
$("close").addEventListener("click", () => void endRound(false));
pose.addEventListener("change", renderView);
part.addEventListener("change", () => viewer?.select(part.value));
$("isometric").addEventListener("click", () => viewer?.look(false));
$("top").addEventListener("click", () => viewer?.look(true));
$("zoom-in").addEventListener("click", () => viewer?.zoom(1.25));
$("zoom-out").addEventListener("click", () => viewer?.zoom(0.8));
void poll();
