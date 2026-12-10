(() => {
  let theme = "light";
  try { if (localStorage.getItem("ufn-theme") === "dark") theme = "dark"; } catch {}
  document.documentElement.dataset.theme = theme;
})();
