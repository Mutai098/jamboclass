document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".flash").forEach((el) => {
    window.setTimeout(() => {
      el.classList.add("flash-hide");
      window.setTimeout(() => el.remove(), 350);
    }, 4000);
  });
  const chat = document.getElementById("chat-body");
  if (chat) chat.scrollTop = chat.scrollHeight;
  const roleSelect = document.getElementById("role-select");
  const roleHelp = document.getElementById("role-help");
  if (roleSelect && roleHelp) {
    roleSelect.addEventListener("change", () => {
      if (roleSelect.value === "client") {
        roleHelp.textContent = "This form is not applicable in your country yet. International learner registration is temporarily unavailable.";
        roleHelp.classList.add("role-unavailable");
      } else {
        roleHelp.textContent = "Tutor applications are open in Kenya, Uganda and Tanzania.";
        roleHelp.classList.remove("role-unavailable");
      }
    });
  }

});

// Country-linked time zone choices for managed client profiles.
const TIMEZONES_BY_COUNTRY = {
  "Antigua and Barbuda": ["America/Antigua"], "Australia": ["Australia/Adelaide", "Australia/Brisbane", "Australia/Darwin", "Australia/Perth", "Australia/Sydney"],
  "Bahamas": ["America/Nassau"], "Barbados": ["America/Barbados"], "Belize": ["America/Belize"], "Botswana": ["Africa/Gaborone"],
  "Burundi": ["Africa/Bujumbura"], "Cameroon": ["Africa/Douala"], "Canada": ["America/St_Johns", "America/Halifax", "America/Toronto", "America/Winnipeg", "America/Edmonton", "America/Vancouver"],
  "Dominica": ["America/Dominica"], "Eswatini": ["Africa/Mbabane"], "Fiji": ["Pacific/Fiji"], "Gambia": ["Africa/Banjul"], "Ghana": ["Africa/Accra"],
  "Grenada": ["America/Grenada"], "Guyana": ["America/Guyana"], "India": ["Asia/Kolkata"], "Ireland": ["Europe/Dublin"], "Jamaica": ["America/Jamaica"],
  "Kenya": ["Africa/Nairobi"], "Lesotho": ["Africa/Maseru"], "Liberia": ["Africa/Monrovia"], "Malawi": ["Africa/Blantyre"], "Malta": ["Europe/Malta"],
  "Mauritius": ["Indian/Mauritius"], "Namibia": ["Africa/Windhoek"], "Nauru": ["Pacific/Nauru"], "New Zealand": ["Pacific/Auckland", "Pacific/Chatham"],
  "Nigeria": ["Africa/Lagos"], "Pakistan": ["Asia/Karachi"], "Papua New Guinea": ["Pacific/Port_Moresby"], "Philippines": ["Asia/Manila"], "Rwanda": ["Africa/Kigali"],
  "Saint Kitts and Nevis": ["America/St_Kitts"], "Saint Lucia": ["America/St_Lucia"], "Saint Vincent and the Grenadines": ["America/St_Vincent"],
  "Seychelles": ["Indian/Mahe"], "Sierra Leone": ["Africa/Freetown"], "Singapore": ["Asia/Singapore"], "Solomon Islands": ["Pacific/Guadalcanal"],
  "South Africa": ["Africa/Johannesburg"], "South Sudan": ["Africa/Juba"], "Sudan": ["Africa/Khartoum"], "Tanzania": ["Africa/Dar_es_Salaam"],
  "Trinidad and Tobago": ["America/Port_of_Spain"], "Uganda": ["Africa/Kampala"], "United Kingdom": ["Europe/London"],
  "United States": ["America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles", "America/Anchorage", "Pacific/Honolulu", "America/Phoenix"],
  "Vanuatu": ["Pacific/Efate"], "Zambia": ["Africa/Lusaka"], "Zimbabwe": ["Africa/Harare"]
};
function populateTimezoneSelect(select, country, preferred) {
  if (!select) return;
  const zones = TIMEZONES_BY_COUNTRY[country] || [];
  const current = preferred || select.dataset.current || ''; 
  select.replaceChildren();
  zones.forEach(zone => {
    const option = document.createElement('option');
    option.value = zone;
    option.textContent = `${zone.replaceAll('_', ' ')} — ${country}`;
    if (zone === current) option.selected = true;
    select.appendChild(option);
  });
  if (current && !zones.includes(current)) {
    const option = document.createElement('option');
    option.value = current; option.textContent = `${current} (saved value)`; option.selected = true;
    select.appendChild(option);
  }
}
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('select[name="country"]').forEach(countrySelect => {
    const form = countrySelect.closest('form');
    const timezoneSelect = form ? form.querySelector('select[name="timezone"]') : null;
    if (!timezoneSelect) return;
    populateTimezoneSelect(timezoneSelect, countrySelect.value, timezoneSelect.dataset.current || timezoneSelect.value);
    countrySelect.addEventListener('change', () => { delete timezoneSelect.dataset.current; populateTimezoneSelect(timezoneSelect, countrySelect.value, ''); });
  });
});

// Referral code is copied by tapping the code itself.
document.addEventListener("DOMContentLoaded", () => {
  const copyButton = document.getElementById("copy-referral-code");
  const status = document.getElementById("referral-copy-status");
  if (!copyButton) return;
  copyButton.addEventListener("click", async () => {
    const code = copyButton.dataset.code || "";
    if (!code) return;
    try {
      await navigator.clipboard.writeText(code);
      if (status) status.textContent = "Copied! Share it with someone.";
    } catch (e) {
      const field = document.createElement("textarea"); field.value = code; field.setAttribute("readonly", "");
      field.style.position = "absolute"; field.style.left = "-9999px"; document.body.appendChild(field); field.select();
      const ok = document.execCommand("copy"); field.remove();
      if (status) status.textContent = ok ? "Copied! Share it with someone." : "Select and copy: " + code;
    }
  });
});


// Open tutor application forms in a centered modal so learner cards never expand.
function openApplicationModal(id) {
  const modal = document.getElementById(id);
  if (!modal) return;
  modal.classList.remove('hidden');
  document.body.classList.add('apply-modal-open');
  const firstField = modal.querySelector('textarea, input, button');
  if (firstField) window.setTimeout(() => firstField.focus(), 30);
}
function closeApplicationModal(id) {
  const modal = document.getElementById(id);
  if (!modal) return;
  modal.classList.add('hidden');
  if (!document.querySelector('.apply-modal:not(.hidden)')) document.body.classList.remove('apply-modal-open');
}
document.addEventListener('keydown', function(event) {
  if (event.key === 'Escape') {
    const openModal = document.querySelector('.apply-modal:not(.hidden)');
    if (openModal) closeApplicationModal(openModal.id);
  }
});
