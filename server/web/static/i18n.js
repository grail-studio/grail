// Grail's words in the language picked (see server/i18n.py): tr('Text') gives
// the text in it, tr('{0} tracks', n) puts n in and picks the right form.
// GRAIL_LANG and GRAIL_WORDS come from /i18n/<lang>.js, loaded just before.
(function () {
  var lang = window.GRAIL_LANG || 'en';
  var words = window.GRAIL_WORDS || {};

  function form(n) {
    n = Math.abs(parseInt(n, 10));
    if (isNaN(n)) return 'other';
    if (lang === 'uk' || lang === 'ru' || lang === 'be') {
      if (n % 10 === 1 && n % 100 !== 11) return 'one';
      if (n % 10 >= 2 && n % 10 <= 4 && !(n % 100 >= 12 && n % 100 <= 14)) return 'few';
      return 'many';
    }
    return n === 1 ? 'one' : 'other';
  }

  window.tr = function (text) {
    var args = Array.prototype.slice.call(arguments, 1);
    var v = Object.prototype.hasOwnProperty.call(words, text) ? words[text] : text;
    if (v && typeof v === 'object') {
      var first = args.find(function (a) { return typeof a === 'number' || /^\d+$/.test(String(a)); });
      var f = form(first);
      v = v[f] || v.other || v.many || text;
    }
    if (args.length) v = v.replace(/\{(\d+)\}/g, function (m, i) { return i < args.length ? String(args[i]) : m; });
    return v;
  };

  // The language picked in Settings: '' follows the browser.
  window.setGrailLang = function (code) {
    document.cookie = 'grail_lang=' + (code || '') + '; path=/; max-age=' + (code ? 31536000 : 0) + '; samesite=lax';
    location.reload();
  };
})();
