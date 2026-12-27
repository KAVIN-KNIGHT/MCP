// Runs before the page is drawn, so a chosen theme does not flash. Without a choice the system decides.
try {
  const chosen = localStorage.getItem("plumbline-theme");
  if (chosen === "light" || chosen === "dark") document.documentElement.dataset.theme = chosen;
} catch { /* storage can be switched off; the system theme still works */ }
