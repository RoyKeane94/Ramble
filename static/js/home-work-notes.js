(function () {
  var section = document.querySelector("[data-work-notes]");
  if (!section) return;

  var tablist = section.querySelector(".work-notes-switch");
  var tabs = Array.prototype.slice.call(section.querySelectorAll(".work-notes-tab"));
  var panels = Array.prototype.slice.call(section.querySelectorAll(".work-note-panel"));
  if (!tablist || tabs.length < 2 || tabs.length !== panels.length) return;

  var index = 0;

  function select(nextIndex, focusTab) {
    if (nextIndex < 0) nextIndex = tabs.length - 1;
    if (nextIndex >= tabs.length) nextIndex = 0;
    index = nextIndex;

    tabs.forEach(function (tab, i) {
      var selected = i === index;
      tab.classList.toggle("is-active", selected);
      tab.setAttribute("aria-selected", selected ? "true" : "false");
      tab.tabIndex = selected ? 0 : -1;
    });

    panels.forEach(function (panel, i) {
      var selected = i === index;
      panel.classList.toggle("is-active", selected);
      panel.setAttribute("aria-hidden", selected ? "false" : "true");
      if (selected) {
        panel.removeAttribute("inert");
        panel.removeAttribute("hidden");
      } else {
        panel.setAttribute("inert", "");
        panel.removeAttribute("hidden");
      }
    });

    if (focusTab) tabs[index].focus();
  }

  tabs.forEach(function (tab, i) {
    tab.addEventListener("click", function () {
      select(i, false);
    });
  });

  tablist.addEventListener("keydown", function (event) {
    var key = event.key;
    if (key === "ArrowRight" || key === "ArrowDown") {
      event.preventDefault();
      select(index + 1, true);
    } else if (key === "ArrowLeft" || key === "ArrowUp") {
      event.preventDefault();
      select(index - 1, true);
    } else if (key === "Home") {
      event.preventDefault();
      select(0, true);
    } else if (key === "End") {
      event.preventDefault();
      select(tabs.length - 1, true);
    }
  });

  section.classList.add("is-ready");
  select(0, false);
})();
