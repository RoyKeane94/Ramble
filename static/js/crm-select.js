(function () {
  var page = document.body.getAttribute("data-app-page");
  if (page !== "crm") return;

  var typeCreateUrl = document.body.getAttribute("data-crm-type-create-url") || "";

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

  function selectedLabel(select) {
    var option = select.options[select.selectedIndex];
    return option ? option.textContent : "";
  }

  function closeAll(except) {
    document.querySelectorAll(".crm-select.is-open").forEach(function (wrap) {
      if (except && wrap === except) return;
      wrap.classList.remove("is-open");
      var trigger = wrap.querySelector(".crm-select-trigger");
      if (trigger) trigger.setAttribute("aria-expanded", "false");
    });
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

    function syncSelection(value) {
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
        button.innerHTML =
          '<span class="crm-select-check" aria-hidden="true">' +
          '<svg viewBox="0 0 16 16" width="14" height="14" focusable="false">' +
          '<path fill="currentColor" d="M6.2 11.1 3.1 8l1.2-1.2 1.9 1.9 5.6-5.6L12.9 4z"/>' +
          "</svg></span>" +
          '<span class="crm-select-option-label">' +
          escapeHtml(option.textContent) +
          "</span>";
        button.addEventListener("click", function () {
          if (select.value !== option.value) {
            select.value = option.value;
            trigger.textContent = selectedLabel(select);
            syncSelection(select.value);
            select.dispatchEvent(new Event("change", { bubbles: true }));
          }
          wrap.classList.remove("is-open");
          trigger.setAttribute("aria-expanded", "false");
        });
        optionsList.appendChild(button);
      });
    }

    var optionsList = document.createElement("div");
    optionsList.className = "crm-select-options";
    menu.appendChild(optionsList);

    wrap._crmSelectRefresh = function () {
      trigger.textContent = selectedLabel(select);
      syncSelection(select.value);
    };

    wrap._crmSelectRefresh();

    if (select.name === "contact_type" && typeCreateUrl) {
      var divider = document.createElement("div");
      divider.className = "crm-select-divider";
      divider.setAttribute("aria-hidden", "true");
      menu.appendChild(divider);

      var addToggle = document.createElement("button");
      addToggle.type = "button";
      addToggle.className = "crm-select-option crm-select-add-toggle";
      addToggle.textContent = "New type…";
      menu.appendChild(addToggle);

      var addPanel = document.createElement("div");
      addPanel.className = "crm-select-add";
      addPanel.hidden = true;
      addPanel.innerHTML =
        '<input type="text" class="field crm-input crm-select-add-input" maxlength="120" placeholder="Type name" aria-label="New type name">' +
        '<button type="button" class="btn btn-primary crm-select-add-btn">Add</button>';
      menu.appendChild(addPanel);

      var addInput = addPanel.querySelector(".crm-select-add-input");
      var addBtn = addPanel.querySelector(".crm-select-add-btn");

      addToggle.addEventListener("click", function () {
        addPanel.hidden = !addPanel.hidden;
        if (!addPanel.hidden) {
          addInput.focus();
        }
      });

      function submitNewType() {
        var label = (addInput.value || "").trim();
        if (!label) {
          addInput.focus();
          return;
        }
        addBtn.disabled = true;
        addInput.disabled = true;
        var body = new FormData();
        body.append("label", label);
        fetch(typeCreateUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "X-CSRFToken": cookieCsrf(),
          },
          body: body,
        })
          .then(function (res) {
            return res.json().then(function (data) {
              data._ok = res.ok;
              return data;
            });
          })
          .then(function (data) {
            if (!data || !data.ok) {
              throw new Error((data && data.error) || "Could not add type.");
            }
            addOptionToTypeSelects(data.slug, data.label);
            select.value = data.slug;
            trigger.textContent = data.label;
            wrap._crmSelectRefresh();
            select.dispatchEvent(new Event("change", { bubbles: true }));
            addInput.value = "";
            addPanel.hidden = true;
            wrap.classList.remove("is-open");
            trigger.setAttribute("aria-expanded", "false");
          })
          .catch(function (err) {
            window.alert(err.message || "Could not add type.");
          })
          .finally(function () {
            addBtn.disabled = false;
            addInput.disabled = false;
          });
      }

      addBtn.addEventListener("click", submitNewType);
      addInput.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          submitNewType();
        }
        if (event.key === "Escape") {
          event.preventDefault();
          addPanel.hidden = true;
        }
      });
    }

    return menu;
  }

  function enhanceSelect(select) {
    if (!select || select.closest("[data-crm-select]")) return;

    var isFilter = select.classList.contains("crm-filter-select");
    var wrap = document.createElement("div");
    wrap.className = "crm-select" + (isFilter ? " crm-select--filter" : " crm-select--field");
    wrap.setAttribute("data-crm-select", "");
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
    trigger.textContent = selectedLabel(select);
    if (select.getAttribute("aria-label")) {
      trigger.setAttribute("aria-label", select.getAttribute("aria-label"));
    }

    var menu = buildMenu(wrap, select, trigger);
    wrap.insertBefore(trigger, select);
    wrap.appendChild(menu);
    if (menu.id) {
      trigger.setAttribute("aria-controls", menu.id);
    }

    trigger.addEventListener("click", function () {
      var open = wrap.classList.toggle("is-open");
      trigger.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) {
        closeAll(wrap);
        wrap.classList.add("is-open");
      }
    });
  }

  var selector =
    "[data-crm-filter-form] select.crm-filter-select, .crm-modal-form select.crm-input";
  document.querySelectorAll(selector).forEach(enhanceSelect);

  document.addEventListener("click", function (event) {
    if (!event.target.closest("[data-crm-select]")) {
      closeAll(null);
    }
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      closeAll(null);
    }
  });
})();