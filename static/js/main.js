// SmartGram Core Frontend Helpers

function initializePage() {
  // Auto dismiss flash alerts after 6 seconds
  setTimeout(function() {
    const alerts = document.querySelectorAll(".alert");
    alerts.forEach(function(alert) {
      alert.style.transition = "opacity 0.5s ease";
      alert.style.opacity = "0";
      setTimeout(() => alert.remove(), 500);
    });
  }, 6000);

  // Star Rating Interaction
  initStarRatings();
  initNavigationMenu();
  initPanchayatSearch();
  initLocationPickers();
  initCsrfProtection();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializePage, { once: true });
} else {
  initializePage();
}

function initCsrfProtection() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  if (!meta) return;
  const token = meta.getAttribute('content');
  if (!token) return;

  document.querySelectorAll('form[method="POST"], form[method="post"]').forEach(function(form) {
    if (!form.querySelector('input[name="csrf_token"]')) {
      const input = document.createElement('input');
      input.type = 'hidden';
      input.name = 'csrf_token';
      input.value = token;
      form.appendChild(input);
    }
  });
}

function initNavigationMenu() {
  const toggle = document.querySelector(".nav-toggle");
  const navigation = document.querySelector("#main-navigation");
  if (!toggle || !navigation) return;

  toggle.addEventListener("click", function() {
    const isOpen = toggle.getAttribute("aria-expanded") === "true";
    toggle.setAttribute("aria-expanded", String(!isOpen));
    toggle.setAttribute("aria-label", isOpen ? "Open navigation menu" : "Close navigation menu");
    navigation.classList.toggle("is-open", !isOpen);
  });

  navigation.querySelectorAll("a").forEach(function(link) {
    link.addEventListener("click", function() {
      toggle.setAttribute("aria-expanded", "false");
      toggle.setAttribute("aria-label", "Open navigation menu");
      navigation.classList.remove("is-open");
    });
  });

  document.addEventListener("keydown", function(event) {
    if (event.key === "Escape" && toggle.getAttribute("aria-expanded") === "true") {
      toggle.setAttribute("aria-expanded", "false");
      toggle.setAttribute("aria-label", "Open navigation menu");
      navigation.classList.remove("is-open");
      toggle.focus();
    }
  });
}

function initPanchayatSearch() {
  document.querySelectorAll("select[name='panchayat_id']").forEach(select => {
    if (select.options.length < 100 || select.dataset.searchReady) return;
    select.dataset.searchReady = "true";

    const search = document.createElement("input");
    search.type = "search";
    search.className = "form-control panchayat-search";
    search.placeholder = "Search by Panchayat, district or LGD code";
    search.setAttribute("aria-label", "Search Gram Panchayats");
    select.parentNode.insertBefore(search, select);

    search.addEventListener("input", function() {
      const query = search.value.trim().toLocaleLowerCase();
      Array.from(select.options).forEach(option => {
        option.hidden = Boolean(query) && !option.textContent.toLocaleLowerCase().includes(query);
      });
      if (select.selectedOptions.length && select.selectedOptions[0].hidden) {
        select.value = "";
      }
    });
  });
}

function initLocationPickers() {
  document.querySelectorAll("[data-location-picker]").forEach(async picker => {
    const district = picker.querySelector(".location-district");
    const taluk = picker.querySelector(".location-taluk");
    const panchayat = picker.querySelector(".location-gram-panchayat");
    if (!district || !taluk || !panchayat) return;

    const allowAll = picker.dataset.allowAll === "true";
    const selectedPanchayat = panchayat.dataset.selectedPanchayat || "";

    function setOptions(select, rows, placeholder, valueField) {
      select.replaceChildren();
      const prompt = document.createElement("option");
      prompt.value = "";
      prompt.textContent = placeholder;
      select.appendChild(prompt);
      rows.forEach(row => {
        const option = document.createElement("option");
        option.value = row[valueField];
        option.textContent = row.name;
        select.appendChild(option);
      });
      select.disabled = false;
    }

    async function fetchOptions(url) {
      let lastError;
      for (let attempt = 0; attempt < 3; attempt += 1) {
        try {
          const response = await fetch(url, { cache: "no-store" });
          if (!response.ok) throw new Error("Location lookup failed.");
          return await response.json();
        } catch (error) {
          lastError = error;
          if (attempt < 2) {
            await new Promise(resolve => setTimeout(resolve, 300 * (attempt + 1)));
          }
        }
      }
      throw lastError;
    }

    function reset(select, placeholder) {
      select.replaceChildren();
      const option = document.createElement("option");
      option.value = "";
      option.textContent = placeholder;
      select.appendChild(option);
      select.disabled = true;
    }

    async function loadTaluks(selectedValue) {
      reset(taluk, district.value ? "-- Choose taluk --" : "-- Select district first --");
      reset(panchayat, "-- Select taluk first --");
      if (!district.value) return;
      const rows = await fetchOptions(
        "/api/locations/taluks?district_id=" + encodeURIComponent(district.value)
      );
      setOptions(taluk, rows, "-- Choose taluk --", "id");
      if (selectedValue) taluk.value = selectedValue;
    }

    async function loadPanchayats(selectedValue) {
      reset(panchayat, "-- Select taluk first --");
      if (!taluk.value) return;
      const rows = await fetchOptions(
        "/api/locations/gram-panchayats?taluk_id=" + encodeURIComponent(taluk.value)
      );
      setOptions(
        panchayat,
        rows.map(row => ({ ...row, name: `${row.name} (LGD ${row.lgd_code})` })),
        allowAll ? "-- All Gram Panchayats --" : "-- Choose Gram Panchayat --",
        "panchayat_id"
      );
      if (selectedValue) panchayat.value = selectedValue;
    }

    try {
      reset(district, allowAll ? "-- All Districts --" : "-- Choose district --");
      if (allowAll) district.disabled = false;
      const districts = await fetchOptions("/api/locations/districts");
      setOptions(district, districts, allowAll ? "-- All Districts --" : "-- Choose district --", "id");

      if (selectedPanchayat) {
        const selectedLocation = await fetchOptions(
          "/api/locations/panchayat?panchayat_id=" + encodeURIComponent(selectedPanchayat)
        );
        district.value = selectedLocation.district_id;
        await loadTaluks(selectedLocation.taluk_id);
        await loadPanchayats(selectedPanchayat);
      }

      district.addEventListener("change", async () => {
        try {
          await loadTaluks("");
        } catch (error) {
          reset(taluk, "Unable to load taluks");
        }
      });
      taluk.addEventListener("change", async () => {
        try {
          await loadPanchayats("");
        } catch (error) {
          reset(panchayat, "Unable to load Gram Panchayats");
        }
      });
    } catch (error) {
      reset(district, "Unable to load districts — refresh to retry");
      reset(taluk, "-- Select district first --");
      reset(panchayat, "-- Select taluk first --");
      console.error("Could not load Panchayat location selectors.", error);
    }
  });
}

function initStarRatings() {
  const ratingContainers = document.querySelectorAll(".interactive-rating");
  ratingContainers.forEach(container => {
    const stars = container.querySelectorAll(".star");
    const input = container.querySelector("input[type='hidden']");

    stars.forEach(star => {
      star.addEventListener("click", function() {
        const val = this.getAttribute("data-value");
        if (input) input.value = val;
        updateStarsDisplay(stars, val);
      });

      star.addEventListener("mouseenter", function() {
        const val = this.getAttribute("data-value");
        updateStarsDisplay(stars, val);
      });
    });

    container.addEventListener("mouseleave", function() {
      const currentVal = input ? input.value : 0;
      updateStarsDisplay(stars, currentVal);
    });
  });
}

function updateStarsDisplay(stars, value) {
  stars.forEach(star => {
    const starVal = parseInt(star.getAttribute("data-value"));
    if (starVal <= value) {
      star.classList.add("active");
      star.innerHTML = "★";
    } else {
      star.classList.remove("active");
      star.innerHTML = "☆";
    }
  });
}
