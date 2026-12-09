(function () {
  document.querySelectorAll("[data-crm-filter-form] .crm-filter-select").forEach(function (select) {
    select.addEventListener("change", function () {
      if (select.form) select.form.submit();
    });
  });

  document.querySelectorAll("form[data-crm-delete]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (!window.confirm("Delete this contact?")) {
        event.preventDefault();
      }
    });
  });

  document.querySelectorAll("form[data-crm-star]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var button = form.querySelector("button.crm-star");
      var row = form.closest("[data-crm-pk]");
      var csrf =
        form.getAttribute("data-crm-csrf") ||
        (form.querySelector('input[name="csrfmiddlewaretoken"]') || {}).value ||
        "";
      if (button) {
        button.disabled = true;
      }
      fetch(form.action, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "X-CSRFToken": csrf,
        },
        body: new FormData(form),
      })
        .then(function (res) {
          return res.json().then(function (data) {
            data._ok = res.ok;
            return data;
          });
        })
        .then(function (data) {
          if (!data || !data.ok) {
            throw new Error((data && data.error) || "Could not update star");
          }
          var starred = !!data.starred;
          if (button) {
            button.classList.toggle("is-starred", starred);
            button.setAttribute("aria-pressed", starred ? "true" : "false");
            button.setAttribute("aria-label", starred ? "Unstar" : "Star");
            button.setAttribute("title", starred ? "Unstar" : "Star");
            button.disabled = false;
          }
          if (row) {
            row.classList.toggle("is-starred", starred);
          }
        })
        .catch(function () {
          if (button) {
            button.disabled = false;
          }
          window.alert("Could not update star. Try again.");
        });
    });
  });

  document.querySelectorAll("form[data-crm-log-call]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var button = form.querySelector('button[type="submit"]');
      var row = form.closest("[data-crm-pk]");
      var label = row ? row.querySelector("[data-crm-last-label]") : null;
      var csrf =
        form.getAttribute("data-crm-csrf") ||
        (form.querySelector('input[name="csrfmiddlewaretoken"]') || {}).value ||
        "";
      if (button) {
        button.disabled = true;
      }
      fetch(form.action, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "X-CSRFToken": csrf,
        },
        body: new FormData(form),
      })
        .then(function (res) {
          return res.json().then(function (data) {
            data._ok = res.ok;
            return data;
          });
        })
        .then(function (data) {
          if (!data || !data.ok) {
            throw new Error((data && data.error) || "Could not log call");
          }
          if (label) {
            var text = data.last_contacted_label || "";
            if (data.channel_label) {
              text += (text ? " · " : "") + data.channel_label;
            }
            label.textContent = text || "—";
          }
          if (button) {
            button.textContent = "Logged";
          }
        })
        .catch(function () {
          if (button) {
            button.disabled = false;
            button.textContent = "Log call";
          }
          window.alert("Could not log call. Try again.");
        });
    });
  });

  var modal = document.getElementById("crm-contact-modal");
  if (modal) {
    var cancelUrl = modal.getAttribute("data-crm-cancel-url") || "";

    function openModal() {
      if (typeof modal.showModal === "function" && !modal.open) {
        modal.showModal();
      }
    }

    function closeModal() {
      if (cancelUrl) {
        window.location.href = cancelUrl;
        return;
      }
      if (typeof modal.close === "function" && modal.open) {
        modal.close();
      }
    }

    document.querySelectorAll("[data-crm-modal-open]").forEach(function (button) {
      button.addEventListener("click", openModal);
    });

    document.querySelectorAll("[data-crm-modal-close]").forEach(function (button) {
      button.addEventListener("click", closeModal);
    });

    modal.addEventListener("click", function (event) {
      if (event.target === modal) closeModal();
    });

    modal.addEventListener("cancel", function (event) {
      if (!cancelUrl) return;
      event.preventDefault();
      window.location.href = cancelUrl;
    });

    if (modal.getAttribute("data-crm-open") === "1") {
      openModal();
    }
  }

  var moreModal = document.getElementById("crm-more-modal");
  if (!moreModal) return;

  var fields = {
    title: moreModal.querySelector("[data-crm-more-title]"),
    website: moreModal.querySelector("[data-crm-more-website]"),
    email: moreModal.querySelector("[data-crm-more-email]"),
    phone: moreModal.querySelector("[data-crm-more-phone]"),
    emailSource: moreModal.querySelector("[data-crm-more-email-source]"),
    source: moreModal.querySelector("[data-crm-more-source]"),
    personalisation: moreModal.querySelector("[data-crm-more-personalisation]"),
    response: moreModal.querySelector("[data-crm-more-response]"),
    reason: moreModal.querySelector("[data-crm-more-reason]"),
    slug: moreModal.querySelector("[data-crm-more-slug]"),
    url: moreModal.querySelector("[data-crm-more-url]"),
  };

  function dash(value) {
    value = (value || "").trim();
    return value || "—";
  }

  function setText(node, value) {
    if (!node) return;
    node.textContent = dash(value);
  }

  function websiteHref(value) {
    value = (value || "").trim();
    if (!value) return "";
    if (/^https?:\/\//i.test(value)) return value;
    return "https://" + value;
  }

  function setLink(node, value, hrefPrefix, openBlank) {
    if (!node) return;
    value = (value || "").trim();
    node.textContent = "";
    if (!value) {
      node.textContent = "—";
      return;
    }
    var link = document.createElement("a");
    link.className = "crm-link";
    if (hrefPrefix === "website") {
      link.href = websiteHref(value);
    } else {
      link.href = hrefPrefix ? hrefPrefix + value : value;
    }
    if (openBlank) {
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    link.textContent = value;
    node.appendChild(link);
  }

  function openMore(button) {
    setText(fields.title, button.getAttribute("data-crm-more-title"));
    setLink(fields.website, button.getAttribute("data-crm-more-website"), "website", true);
    setLink(fields.email, button.getAttribute("data-crm-more-email"), "mailto:");
    setLink(fields.phone, button.getAttribute("data-crm-more-phone"), "tel:");
    setText(fields.emailSource, button.getAttribute("data-crm-more-email-source"));
    setText(fields.source, button.getAttribute("data-crm-more-source"));
    setText(fields.personalisation, button.getAttribute("data-crm-more-personalisation"));
    setText(fields.response, button.getAttribute("data-crm-more-response"));
    setText(fields.reason, button.getAttribute("data-crm-more-reason"));
    setText(fields.slug, button.getAttribute("data-crm-more-slug"));
    setLink(fields.url, button.getAttribute("data-crm-more-url"), "", true);
    if (typeof moreModal.showModal === "function" && !moreModal.open) {
      moreModal.showModal();
    }
  }

  function closeMore() {
    if (typeof moreModal.close === "function" && moreModal.open) {
      moreModal.close();
    }
  }

  document.querySelectorAll("[data-crm-more-open]").forEach(function (button) {
    button.addEventListener("click", function () {
      openMore(button);
    });
  });

  moreModal.querySelectorAll("[data-crm-more-close]").forEach(function (button) {
    button.addEventListener("click", closeMore);
  });

  moreModal.addEventListener("click", function (event) {
    if (event.target === moreModal) closeMore();
  });
})();
