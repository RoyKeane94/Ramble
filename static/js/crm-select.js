(function () {
  var page = document.body.getAttribute("data-app-page");
  if (page !== "crm") return;

  var selectIdCounter = 0;

  function restoreNativeSelect(select) {
    if (!select) return;
    var wrap = select.closest("[data-crm-select]");
    if (!wrap) return;
    var trigger = wrap.querySelector(".crm-select-trigger");
    if (trigger) trigger.remove();
    var menu = wrap.querySelector(".crm-select-menu");
    if (menu) menu.remove();
    select.classList.remove("crm-select-native", "visually-hidden");
    select.removeAttribute("tabindex");
    wrap.parentNode.insertBefore(select, wrap);
    wrap.remove();
  }

  function cookieCsrf() {
    var match = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function escapeHtml(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function triggerLabel(select) {
    var option = select.options[select.selectedIndex];
    if (!option) return "";
    if (select.name === "contact_type" && option.value === "") {
      return "No type";
    }
    return option.textContent;
  }

  function menuForWrap(wrap) {
    return wrap._crmSelectMenu || wrap.querySelector(".crm-select-menu");
  }

  function attachMenu(wrap, menu) {
    wrap._crmSelectMenu = menu;
    menu.setAttribute("data-crm-select-owner", wrap.dataset.crmSelectId || "");
    if (menu.parentNode !== wrap) {
      wrap.appendChild(menu);
    }
  }

  function resetMenuPosition(wrap) {
    var menu = menuForWrap(wrap);
    if (!menu) return;
    menu.classList.remove("is-open", "is-fixed", "is-portaled");
    menu.style.position = "";
    menu.style.left = "";
    menu.style.top = "";
    menu.style.width = "";
    menu.style.minWidth = "";
    menu.style.maxWidth = "";
    menu.style.maxHeight = "";
    menu.style.zIndex = "";
    menu.scrollTop = 0;
    attachMenu(wrap, menu);
  }

  function closeAll(except) {
    document.querySelectorAll("[data-crm-select].is-open").forEach(function (wrap) {
      if (except && wrap === except) return;
      wrap.classList.remove("is-open");
      var trigger = wrap.querySelector(".crm-select-trigger");
      if (trigger) trigger.setAttribute("aria-expanded", "false");
      resetMenuPosition(wrap);
    });
  }

  function positionMenu(wrap, trigger, menu) {
    var inModal = !!wrap.closest(".crm-modal");
    var rect = trigger.getBoundingClientRect();
    var gap = 6;
    var viewportPad = 12;
    var spaceBelow = window.innerHeight - rect.bottom - viewportPad;
    var spaceAbove = rect.top - viewportPad;
    var maxHeight = Math.min(320, Math.max(spaceBelow, spaceAbove) - gap);
    if (maxHeight < 160) {
      maxHeight = Math.min(320, window.innerHeight - viewportPad * 2);
    }

    if (inModal) {
      document.body.appendChild(menu);
      menu.classList.add("is-portaled", "is-fixed", "is-open");
    } else {
      menu.classList.add("is-open");
      menu.classList.remove("is-portaled", "is-fixed");
      attachMenu(wrap, menu);
    }

    if (inModal) {
      menu.style.position = "fixed";
      menu.style.left = Math.max(viewportPad, rect.left) + "px";
      menu.style.width = rect.width + "px";
      menu.style.minWidth = rect.width + "px";
      menu.style.maxWidth = Math.min(320, window.innerWidth - viewportPad * 2) + "px";
      menu.style.maxHeight = maxHeight + "px";
      menu.style.zIndex = "10050";

      var openBelow = spaceBelow >= spaceAbove;
      if (openBelow) {
        menu.style.top = rect.bottom + gap + "px";
      } else {
        menu.style.top = Math.max(viewportPad, rect.top - gap - maxHeight) + "px";
      }
    }

    var optionsPane = menu.querySelector(".crm-select-options");
    if (optionsPane) {
      optionsPane.scrollTop = 0;
    }
    menu.scrollTop = 0;
  }

  function addOptionToTypeSelects(slug, label) {
    document.querySelectorAll('select[name="contact_type"], select[name="type"]').forEach(function (
      select
    ) {
      var exists = Array.prototype.some.call(select.options, function (opt) {
        return opt.value === slug;
      });
      if (!exists) {
        var option = document.createElement("option");
        option.value = slug;
        option.textContent = label;
        var blank = select.querySelector('option[value=""]');
        if (blank && blank.nextSibling) {
          select.insertBefore(option, blank.nextSibling);
        } else {
          select.appendChild(option);
        }
      }
      var wrap = select.closest("[data-crm-select]");
      if (wrap && wrap._crmSelectRefresh) {
        wrap._crmSelectRefresh();
      }
    });
  }

  function buildMenu(wrap, select, trigger) {
    var menu = document.createElement("div");
    menu.className = "crm-select-menu";
    menu.setAttribute("role", "listbox");
    if (wrap.id) {
      menu.id = wrap.id + "-menu";
    }

    menu.addEventListener("mousedown", function (event) {
      event.stopPropagation();
    });

    var optionsList = document.createElement("div");
    optionsList.className = "crm-select-options";
    menu.appendChild(optionsList);

    function closeMenu() {
      wrap.classList.remove("is-open");
      trigger.setAttribute("aria-expanded", "false");
      resetMenuPosition(wrap);
    }

    function syncSelection() {
      optionsList.innerHTML = "";
      Array.prototype.forEach.call(select.options, function (option) {
        if (option.disabled) return;
        var button = document.createElement("button");
        button.type = "button";
        button.className = "crm-select-option";
        button.setAttribute("role", "option");
        button.dataset.value = option.value;
        if (option.value === select.value) {
          button.classList.add("is-selected");
          button.setAttribute("aria-selected", "true");
        } else {
          button.setAttribute("aria-selected", "false");
        }
        var labelText = option.textContent;
        if (select.name === "contact_type" && option.value === "") {
          labelText = "No type";
        }
        button.innerHTML =
          '<span class="crm-select-check" aria-hidden="true">' +
          '<svg viewBox="0 0 16 16" width="14" height="14" focusable="false">' +
          '<path fill="currentColor" d="M6.2 11.1 3.1 8l1.2-1.2 1.9 1.9 5.6-5.6L12.9 4z"/>' +
          "</svg></span>" +
          '<span class="crm-select-option-label">' +
          escapeHtml(labelText) +
          "</span>";
        button.addEventListener("click", function () {
          if (select.value !== option.value) {
            select.value = option.value;
            trigger.textContent = triggerLabel(select);
            syncSelection();
            select.dispatchEvent(new Event("change", { bubbles: true }));
          }
          closeMenu();
        });
        optionsList.appendChild(button);
      });
    }

    wrap._crmSelectRefresh = function () {
      trigger.textContent = triggerLabel(select);
      syncSelection();
    };

    wrap._crmSelectRefresh();

    return menu;
  }

  function enhanceSelect(select) {
    if (!select || select.closest("[data-crm-select]")) return;
    var inModal = !!select.closest(".crm-modal-form");
    if (inModal && select.name !== "contact_type") return;
    if (!inModal && select.classList.contains("crm-native-select")) return;
    if (!select.classList.contains("crm-filter-select")) return;

    var isFilter = select.classList.contains("crm-filter-select");
    var wrap = document.createElement("div");
    wrap.className = "crm-select" + (isFilter ? " crm-select--filter" : " crm-select--field");
    wrap.setAttribute("data-crm-select", "");
    selectIdCounter += 1;
    wrap.dataset.crmSelectId = String(selectIdCounter);
    if (select.id) {
      wrap.id = select.id + "-wrap";
    }

    var parent = select.parentNode;
    parent.insertBefore(wrap, select);
    wrap.appendChild(select);

    select.classList.add("crm-select-native", "visually-hidden");
    select.tabIndex = -1;

    var trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = isFilter
      ? "crm-select-trigger crm-filter-select"
      : "crm-select-trigger crm-input field";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.textContent = triggerLabel(select);
    if (select.getAttribute("aria-label")) {
      trigger.setAttribute("aria-label", select.getAttribute("aria-label"));
    }

    var menu = buildMenu(wrap, select, trigger);
    wrap.insertBefore(trigger, select);
    attachMenu(wrap, menu);
    if (menu.id) {
      trigger.setAttribute("aria-controls", menu.id);
    }

    trigger.addEventListener("click", function (event) {
      event.stopPropagation();
      var willOpen = !wrap.classList.contains("is-open");
      closeAll(wrap);
      if (willOpen) {
        wrap._crmSelectRefresh();
        wrap.classList.add("is-open");
        trigger.setAttribute("aria-expanded", "true");
        positionMenu(wrap, trigger, menu);
      } else {
        trigger.setAttribute("aria-expanded", "false");
        resetMenuPosition(wrap);
      }
    });
  }

  document.querySelectorAll(".crm-modal-form select").forEach(function (select) {
    if (select.name === "contact_type") return;
    restoreNativeSelect(select);
    select.classList.remove("crm-select-native", "visually-hidden");
    select.removeAttribute("tabindex");
  });

  document
    .querySelectorAll(
      "[data-crm-filter-form] select.crm-filter-select, .crm-modal-form select[name='contact_type'].crm-filter-select"
    )
    .forEach(enhanceSelect);

  window.addEventListener("resize", function () {
    document.querySelectorAll("[data-crm-select].is-open").forEach(function (wrap) {
      var trigger = wrap.querySelector(".crm-select-trigger");
      var menu = menuForWrap(wrap);
      if (trigger && menu) {
        positionMenu(wrap, trigger, menu);
      }
    });
  });

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-crm-select]")) return;
    if (event.target.closest(".crm-select-menu.is-open")) return;
    closeAll(null);
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      closeAll(null);
    }
  });
})();