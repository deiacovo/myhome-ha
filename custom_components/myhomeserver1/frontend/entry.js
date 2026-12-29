// Load the local catalogs once per module version. Profile changes then need no network.
const version = new URL(import.meta.url).search;
const catalogs = await Promise.all(["en", "it", "fr", "de", "es"].map(async language => {
  try {
    const url = new URL(`./translations/${language}.json${version}`, import.meta.url);
    const response = await fetch(url);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return [language, await response.json()];
  } catch (error) {
    // Keep the panel usable even if a single catalog is temporarily unavailable.
    console.warn(`MyHome: unable to load ${language} translations`, error);
    return [language, {}];
  }
}));
globalThis.myhomeTranslations = Object.fromEntries(catalogs);
await import(`./panel.js${version}`);
