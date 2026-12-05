const session = crypto.randomUUID().replaceAll("-", "");
const excluded = new WeakSet();
let current = null;
let heartbeat = 0;
let active = false;
let pending = false;
let pausedAt = 0;
let connection = false;

function text(value) {
  return typeof value === "string" ? value.trim().replace(/\s+/g, " ").slice(0, 180) : "";
}

function eligible(media) {
  return media instanceof HTMLMediaElement && !media.ended && !media.mediaKeys && !excluded.has(media);
}

function metadata() {
  const provided = navigator.mediaSession?.metadata;
  const title = text(provided?.title) || text(document.querySelector(
    "ytd-watch-metadata h1, ytmusic-player-bar .title, [data-testid='now-playing-widget'] [data-testid='context-item-link']"
  )?.textContent);
  const artist = text(provided?.artist) || text(document.querySelector(
    "ytd-watch-metadata #owner #channel-name a, ytmusic-player-bar .byline a"
  )?.textContent);
  return { title, artist };
}

function release() {
  clearTimeout(heartbeat);
  if (active) chrome.runtime.sendMessage({ type: "playback", media: { id: session, closed: true } }).catch(() => {});
  active = false;
}

async function publish() {
  clearTimeout(heartbeat);
  if (pending || !eligible(current)) {
    if (!pending) release();
    return;
  }
  const selected = current;
  const { title, artist } = metadata();
  pending = true;
  try {
    if (title) {
      const duration = Number.isFinite(selected.duration) ? selected.duration : null;
      active = true;
      const answer = await chrome.runtime.sendMessage({
        type: "playback",
        media: { id: session, title, artist, playing: !selected.paused, duration,
          position: selected.currentTime, seek: duration > 0 && selected.seekable.length > 0 },
      });
      if (answer?.unpaired) {
        current = null;
        active = false;
        return;
      }
      connection = answer?.connected === true;
      if (current === selected && eligible(selected)) {
        if (answer?.command === "Pause") selected.pause();
        if (answer?.command === "Play") await selected.play();
        if (answer?.command === "Seek" && duration > 0 && selected.seekable.length > 0
            && typeof answer.fraction === "number" && answer.fraction >= 0 && answer.fraction <= 1) {
          selected.currentTime = duration * answer.fraction;
        }
      }
    } else {
      release();
    }
  } catch {
    // The app or the tab may close between updates.
    connection = false;
  } finally {
    pending = false;
    if (eligible(current) && (!current.paused || Date.now() - pausedAt < 32000)) {
      heartbeat = setTimeout(publish, connection ? 3250 : 12000);
    }
  }
}

function choose(media) {
  if (eligible(media) && !media.paused) {
    current = media;
    pausedAt = 0;
    publish();
  }
}

document.addEventListener("playing", event => choose(event.target), true);
for (const event of ["pause", "seeked", "loadedmetadata"]) {
  document.addEventListener(event, e => {
    if (e.target !== current) return;
    if (event === "pause") pausedAt = Date.now();
    publish();
  }, true);
}
for (const event of ["ended", "emptied", "encrypted"]) {
  document.addEventListener(event, e => {
    if (event === "encrypted" && e.target instanceof HTMLMediaElement) excluded.add(e.target);
    if (e.target === current) { current = null; release(); }
  }, true);
}
window.addEventListener("pagehide", release);
chrome.runtime.sendMessage({ type: "paired" }).then(answer => {
  if (answer?.paired) choose([...document.querySelectorAll("video, audio")].find(item => !item.paused));
}).catch(() => {});
