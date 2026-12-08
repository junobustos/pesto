(function (root) {
  'use strict';

  // Esc closes a dialog without setting returnValue, and a previous confirm
  // leaves returnValue as "ok". Clear it before the dialog opens, and accept
  // only the Accept button.
  function ask(dialog, copyEl, acceptEl, copyText, acceptLabel) {
    copyEl.textContent = copyText;
    acceptEl.textContent = acceptLabel || 'Continue';
    dialog.returnValue = '';
    dialog.showModal();
    return new Promise(resolve => {
      dialog.addEventListener('close', () => resolve(dialog.returnValue === 'ok'), { once: true });
    });
  }

  root.PestoAsk = { ask };
})(typeof window === 'undefined' ? globalThis : window);
