(function () {
  function confirmDelete(message) {
    return window.confirm(message || "Delete this post?");
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    var message = form.getAttribute("data-confirm");
    if (!message) return;
    if (!confirmDelete(message)) event.preventDefault();
  });

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!(target instanceof Element)) return;
    var button = target.closest("[data-confirm]");
    if (!button || button.tagName !== "BUTTON") return;
    if (button.form && button.form.getAttribute("data-confirm")) return;
    var message = button.getAttribute("data-confirm");
    if (!confirmDelete(message)) {
      event.preventDefault();
      event.stopPropagation();
    }
  });
})();
