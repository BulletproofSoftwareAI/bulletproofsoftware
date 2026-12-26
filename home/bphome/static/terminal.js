/* terminal.js: the Terminal page's screen (Task 4.4, Milestone 4 slice S9; since the owner's
 * ruling W2, ghostty-web 0.4.0, Ghostty's terminal engine as WebAssembly).
 *
 * The page, this script and ghostty-web are the home app's own files: the browser never gets
 * a page or a script from the workspace container, whose every byte the agent controls. The
 * one thing the page takes from there is the terminal's byte stream, over the one WebSocket
 * Caddy relays, /terminal/ws, after the login gate and an exact Origin check, to ttyd in the
 * workspace container. Loaded from the page's <head> as an ES module file, which imports
 * ghostty-web's own module, MODULE_PATH (the content security policy allows no inline script).
 * The import is dynamic so that a module that does not load is caught like an engine that
 * does not start: see ENGINE_FAILED below.
 *
 * The WebAssembly engine is loaded from this app, WASM_PATH, through Ghostty.load(path), and
 * handed to the terminal: ghostty-web's init() takes no path and tries the copy inlined in
 * ghostty-web.js as a data: URI first (coder/ghostty-web issue #188), so it is not called.
 * Compiling it needs 'wasm-unsafe-eval' in this page's policy, and only that.
 *
 * ttyd's protocol, as measured on 1.7.7 (docs/base-images.md, "ttyd (Task 4.4)"):
 *   - subprotocol "tty"; nothing starts until the first message, the JSON
 *     {"AuthToken": "", "columns": c, "rows": r} (ttyd runs without credentials: the gate in
 *     front of it is the login);
 *   - to the server, the first byte is the type: "0" input, "1" a resize (JSON columns and
 *     rows); "2" and "3" (pause, resume) are not sent, they changed nothing on 1.7.7;
 *   - from the server, binary frames: "0" output, "1" the window title, "2" preferences.
 * Output goes to term.write (in show) only, the title to textContent only, and the preferences are
 * never applied: nothing the socket sends is evaluated or inserted as markup.
 * Input is onData only. xterm.js also had onBinary, for mouse reports in the X10 encoding
 * (bytes that are not UTF-8); ghostty-web 0.4.0 has no such event and sends no mouse report:
 * everything it sends (keys, paste, the wheel as arrow keys on the alternate screen, the
 * terminal's answers to queries) is a string through onData, so onBinary needs no shim.
 * Paste does: ghostty-web 0.4.0 listens for "paste" on the element given to term.open(), and
 * that handler (ghostty-web.js:963, handlePaste) sends the clipboard's text raw, with no
 * bracketed-paste markers, so a multi-line paste into a program that asked for them (bash,
 * Claude Code: DEC mode 2004) would run line by line. Only the public term.paste() brackets
 * the text, with ESC [200~ and ESC [201~, when the program set mode 2004 (ghostty-web.js:2408).
 * So right after term.open(screen), one capture-phase "paste" listener on the screen (its hidden
 * textarea is inside it, ghostty-web.js:2332) stops the event before either of ghostty-web's
 * listeners sees it (the screen's own, and the textarea's at ghostty-web.js:2368), and
 * sends the clipboard's text/plain through term.paste(), first cleaned by cleanPaste: every
 * ESC [200~ and ESC [201~ removed, until none is left, so the pasted text cannot end the bracket
 * early and be read as typed keys; then CR LF and LF turned into CR, as xterm.js prepares a
 * paste, so each line arrives as Enter does.
 * When the socket closes, one plain line says so with a Reconnect button. There is no
 * automatic retry, and the button cannot start a new connection sooner than RETRY_MS after
 * the last one. The session outlives the connection (the owner's ruling 46): a reconnect joins it, and
 * its last output comes again, so a reconnect first writes RESET, RIS (ESC c), to the screen:
 * the old copy and whatever was left set (the alternate screen, a hidden cursor, mouse tracking,
 * bracketed paste, keyboard modes) are cleared before that. Terminal.reset() is not used: in 0.4.0 it
 * frees the engine and makes a new one, but the selection manager keeps the freed one
 * (docs/base-images.md, "ghostty-web for the Terminal page").
 * ghostty-web 0.4.0 does not end a selection when the user types, so a marked text stayed
 * marked. onData therefore clears it when the user types or pastes. The engine's own
 * answers to a program's queries leave through onData too, inside term.write: `writing` tells
 * them apart, so a program's output never takes away what the user is about to copy.
 * FitAddon.fit() ignores every call within 50 ms of its last resize, so the last size of a
 * window being dragged was lost: refit() asks once more, REFIT_MS after the last change.
 * If the engine does not start (the module or the WebAssembly does not load, or ghostty-web
 * is not the API this script expects), the console gets one fixed line, ENGINE_FAILED, and
 * the closed line shows its own fixed text with no Reconnect, which could not help: nothing
 * from the error itself is shown or logged. Copy and scrollback are ghostty-web's defaults;
 * paste is the shim above.
 */
var MODULE_PATH = "/static/ghostty/ghostty-web.js";
var SOCKET_PATH = "/terminal/ws";
var WASM_PATH = "/static/ghostty/ghostty-vt.wasm";
var RETRY_MS = 5000;
var REFIT_MS = 100;
var RESET = "\x1bc";
var ENGINE_FAILED = "terminal: the screen engine did not start";
var ENGINE_FAILED_TEXT = "The terminal screen could not start. Reload the page to try again.";
var PASTE_START = "\x1b[200~";
var PASTE_END = "\x1b[201~";
// The same two markers with the 8-bit CSI (U+009B), which some parsers also read as CSI.
var PASTE_START_C1 = "\u009b200~";
var PASTE_END_C1 = "\u009b201~";

// One pass: a marker is taken away as soon as its "~" is read, so what stands before it meets
// what comes after it, and a marker formed that way is found at its own "~".
function cleanPaste(text) {
  var kept = [];
  for (var i = 0; i < text.length; i++) {
    kept.push(text[i]);
    if (text[i] === "~") {
      var end = kept.slice(-PASTE_START.length).join("");
      [PASTE_START, PASTE_END, PASTE_START_C1, PASTE_END_C1].forEach(function (marker) {
        if (end.endsWith(marker)) {
          kept.length -= marker.length;
        }
      });
    }
  }
  return kept.join("").replace(/\r?\n/g, "\r");
}

async function engine(screen) {
  var mod = await import(MODULE_PATH);
  if (typeof mod.Terminal !== "function" || typeof mod.FitAddon !== "function" ||
      !mod.Ghostty || typeof mod.Ghostty.load !== "function") {
    throw new TypeError("not the ghostty-web API");
  }
  var ghostty = await mod.Ghostty.load(WASM_PATH);
  var term = new mod.Terminal({ cursorBlink: true, ghostty: ghostty });
  var fit = new mod.FitAddon();
  term.loadAddon(fit);
  term.open(screen);
  screen.addEventListener("paste", function (event) {
    event.preventDefault();
    event.stopImmediatePropagation();
    var text = event.clipboardData ? event.clipboardData.getData("text/plain") : "";
    if (text) {
      term.paste(cleanPaste(text));
    }
  }, true);
  return { term: term, fit: fit };
}

async function start() {
  var screen = document.getElementById("terminal-screen");
  var title = document.getElementById("terminal-title");
  var closed = document.getElementById("terminal-closed");
  var again = document.getElementById("terminal-reconnect");
  if (!screen || !title || !closed || !again) {
    window.console.error(ENGINE_FAILED);
    return;
  }
  var term;
  var fit;
  try {
    var parts = await engine(screen);
    term = parts.term;
    fit = parts.fit;
  } catch (err) {
    // A fixed line only: never the error's own text.
    window.console.error(ENGINE_FAILED);
    again.hidden = true;
    again.disabled = true;
    // This replaces the closed line's children, the Reconnect button with them: the two lines
    // above are a belt for the case where it ever stops being a child. No Reconnect either way.
    closed.textContent = ENGINE_FAILED_TEXT;
    closed.hidden = false;
    return;
  }

  var encoder = new TextEncoder();
  var decoder = new TextDecoder();

  var socket = null;
  var lastAttempt = 0;

  function send(type, bytes) {
    if (socket === null || socket.readyState !== window.WebSocket.OPEN) {
      return;
    }
    var message = new Uint8Array(bytes.length + 1);
    message[0] = type.charCodeAt(0);
    message.set(bytes, 1);
    socket.send(message);
  }

  function fitNow() {
    try {
      fit.fit();
    } catch (err) {
      // not laid out yet (a hidden or zero-sized screen): the next resize fits it
    }
  }

  var refitTimer = 0;
  function refit() {
    fitNow();
    window.clearTimeout(refitTimer);
    refitTimer = window.setTimeout(fitNow, REFIT_MS);
  }

  var writing = false;
  function show(output) {
    writing = true;
    try {
      term.write(output);
    } finally {
      writing = false;
    }
  }

  term.onData(function (data) {
    if (!writing && term.hasSelection()) {
      term.clearSelection();
    }
    send("0", encoder.encode(data));
  });
  term.onResize(function (size) {
    send("1", encoder.encode(JSON.stringify({ columns: size.cols, rows: size.rows })));
  });

  function connect() {
    if (lastAttempt !== 0) {
      show(RESET);  // the session's last output comes again
    }
    lastAttempt = Date.now();
    closed.hidden = true;
    again.disabled = true;
    var ws = new window.WebSocket("ws://" + window.location.host + SOCKET_PATH, ["tty"]);
    ws.binaryType = "arraybuffer";
    socket = ws;
    ws.onopen = function () {
      refit();
      ws.send(JSON.stringify({ AuthToken: "", columns: term.cols, rows: term.rows }));
      term.focus();
    };
    ws.onmessage = function (event) {
      if (!(event.data instanceof ArrayBuffer) || event.data.byteLength === 0) {
        return;
      }
      var data = new Uint8Array(event.data);
      if (data[0] === 0x30) {
        show(data.subarray(1));
      } else if (data[0] === 0x31) {
        title.textContent = decoder.decode(data.subarray(1));
      }
      // 0x32, the server's preferences, and anything else: ignored
    };
    ws.onclose = function () {
      if (socket !== ws) {
        return;
      }
      socket = null;
      closed.hidden = false;
      var wait = Math.max(0, RETRY_MS - (Date.now() - lastAttempt));
      window.setTimeout(function () {
        again.disabled = false;
      }, wait);
    };
  }

  again.addEventListener("click", function () {
    if (socket === null && Date.now() - lastAttempt >= RETRY_MS) {
      connect();
    }
  });
  if (typeof window.ResizeObserver === "function") {
    new window.ResizeObserver(refit).observe(screen);
  } else {
    window.addEventListener("resize", refit);
  }
  refit();
  connect();
}

start();
