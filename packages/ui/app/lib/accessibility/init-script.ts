import {
  FLAG_ATTRIBUTES,
  SETTINGS_STORAGE_KEY,
  TEXT_SIZES,
} from '@/lib/accessibility/settings';

/**
 * Blocking inline script for the root layout <head>. Applies saved
 * accessibility preferences to <html> before first paint, so a user at 150%
 * text with high contrast never sees the default layout flash first (same
 * technique as next-themes for the theme).
 *
 * It is a string, not a bundled function, because it must run before any
 * JavaScript loads. It mirrors parseSettings + applySettings in settings.ts;
 * a test executes it against those functions to catch drift.
 */
export const ACCESSIBILITY_INIT_SCRIPT = `(function(){try{var s=JSON.parse(localStorage.getItem(${JSON.stringify(
  SETTINGS_STORAGE_KEY,
)})||"null");if(!s||typeof s!=="object")return;var r=document.documentElement,f=${JSON.stringify(
  FLAG_ATTRIBUTES,
)},z=${JSON.stringify(
  TEXT_SIZES,
)};if(z.indexOf(s.textSize)>0)r.style.fontSize=s.textSize+"%";for(var i=0;i<f.length;i++){if(s[f[i][0]]===true)r.setAttribute(f[i][1],"on")}}catch(e){}})();`;
