const NOTES = [
  "Signed update channels for package and boot artifacts",
  "Offline rollback to the previous root snapshot",
  "Panfrost AFBC repacking stays in the device layer",
  "First-boot PIN provisioning uses the passcode vault",
  "Sandboxed app UIDs get private state directories",
  "Wayland surfaces share the compositor frame clock",
  "Touch scrolling with kinetic deceleration",
  "System fonts and high-DPI scaling",
  "Virtual keyboard and IME integration",
  "Portal-based file chooser access",
  "Accessibility tree bridged to AT-SPI",
  "Low-memory footprint on 4 GB devices",
];

const status = document.getElementById("status");
const detail = document.getElementById("detail");
const percent = document.getElementById("percent");
const fill = document.getElementById("fill");
const progress = document.querySelector(".progress");
const notes = document.getElementById("notes");

for (const [index, note] of NOTES.entries()) {
  const item = document.createElement("li");
  item.textContent = `${String(index + 1).padStart(2, "0")}  ${note}`;
  notes.appendChild(item);
}

function setState(statusText, detailText, fraction) {
  status.textContent = statusText;
  detail.textContent = detailText;
  percent.textContent = `${Math.round(fraction * 100)}%`;
  fill.style.width = `${fraction * 100}%`;
  progress.setAttribute("aria-valuenow", String(Math.round(fraction * 100)));
}

document.getElementById("check").addEventListener("click", () => {
  setState("Up to date", "0.2.3-BETA-1.3 · checked just now", 0);
});

document.getElementById("download").addEventListener("click", () => {
  setState("Downloading update", "0.2.3-BETA-1.3 · 33 MB / 48 MB", 0.68);
});

document.getElementById("install").addEventListener("click", () => {
  setState("Ready to install", "Restart before boot artifacts change", 1);
});
