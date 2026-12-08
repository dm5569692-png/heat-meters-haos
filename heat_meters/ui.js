"use strict";

let refreshNoticeTimer;

async function requestJson(url, options = {}) {
  const response = await fetch(url, { ...options, headers: { Accept: "application/json" } });
  if (!response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error("Сеанс мог завершиться. Проверьте подключение и вход в приложение.");
  }
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.message), { field: data.field });
  return data;
}

function showStatus(status, message, error = false, running = false) {
  status.hidden = !message;
  status.classList.toggle("failure", error);
  if (status.textContent !== message) status.textContent = message;
  if (status.closest(".refresh")) {
    clearTimeout(refreshNoticeTimer);
    if (message && !running) {
      refreshNoticeTimer = setTimeout(() => { status.hidden = true; }, 5000);
    }
  } else if (message) {
    status.scrollIntoView({ block: "nearest" });
  }
}

async function waitForReadings(first, status) {
  let result = first;
  while (result.state === "running") {
    showStatus(status, result.message, false, true);
    await new Promise((resolve) => setTimeout(resolve, 1200));
    result = await requestJson("refresh-status");
  }
  if (result.state === "done") {
    // Keep the search and sorting selected when refreshing the table.
    const response = await fetch(window.location.href);
    if (!response.ok) throw new Error(result.message + ". Обновите страницу для просмотра.");
    const updated = new DOMParser().parseFromString(await response.text(), "text/html");
    const previous = document.getElementById("meter-results");
    const results = updated.getElementById("meter-results");
    if (!previous || !results) throw new Error(result.message + ". Обновите страницу для просмотра.");
    previous.replaceWith(results);
    bindForms(results);
  }
  showStatus(status, result.message, result.state === "error");
}

function bindForms(container) {
  container.querySelectorAll("form[data-live]").forEach((form) => {
    const serial = form.elements.namedItem("serial");
    const passport = form.elements.namedItem("passport_number");
    if (serial && passport) {
      serial.addEventListener("input", () => {
        const value = serial.value.trim();
        passport.value = value.replace(/^([0-9]{2})([0-9]{6})$/, "$1-$2");
      });
    }
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const status = form.querySelector(".form-status");
      form.querySelector("[aria-invalid=true]")?.removeAttribute("aria-invalid");
      const action = event.submitter?.getAttribute("formaction") || form.getAttribute("action");
      const data = new URLSearchParams(new FormData(form));
      const buttons = Array.from(form.querySelectorAll("button:not([type=button])"));
      buttons.forEach((button) => { button.disabled = true; });
      form.setAttribute("aria-busy", "true");
      showStatus(status, "");
      try {
        const result = await requestJson(action, { method: "POST", body: data });
        if (result.location) {
          window.location.assign(result.location);
        } else if (action === "refresh-meters") {
          await waitForReadings(result, status);
        } else {
          showStatus(status, result.message);
        }
      } catch (error) {
        const field = error.field && form.elements.namedItem(error.field);
        const label = field instanceof HTMLElement && field.closest("label");
        if (label) {
          label.append(status);
          field.setAttribute("aria-invalid", "true");
          field.focus({ preventScroll: true });
        } else {
          form.append(status);
        }
        showStatus(status, error.message || "Не удалось выполнить запрос", true);
      } finally {
        buttons.forEach((button) => { button.disabled = false; });
        form.removeAttribute("aria-busy");
      }
    });
  });
}

bindForms(document);

const meterSearch = document.querySelector(".filters input[type=search]");
if (meterSearch?.value) {
  meterSearch.addEventListener("input", () => {
    if (!meterSearch.value) meterSearch.form.requestSubmit();
  });
}

document.addEventListener("click", (event) => {
  const trigger = event.target.closest("[data-dialog]");
  if (trigger) {
    const dialog = document.getElementById(trigger.dataset.dialog);
    if (dialog instanceof HTMLDialogElement) dialog.showModal();
  }
  const close = event.target.closest("[data-close-dialog]");
  if (close) close.closest("dialog")?.close();
});

document.querySelectorAll("[data-copy]").forEach((button) => {
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
      button.textContent = "Ссылка скопирована";
    } catch {
      const link = document.querySelector(".external-address a");
      const selection = window.getSelection();
      if (link && selection) {
        const range = document.createRange();
        range.selectNodeContents(link);
        selection.removeAllRanges();
        selection.addRange(range);
      }
      button.textContent = "Скопируйте выделенную ссылку";
    }
  });
});
