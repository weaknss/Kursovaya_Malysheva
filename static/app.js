(() => {
  'use strict';

  function setupLineEditor(containerId, templateId, addButtonId) {
    const container = document.getElementById(containerId);
    const template = document.getElementById(templateId);
    const addButton = document.getElementById(addButtonId);
    if (!container || !template || !addButton) return;

    addButton.addEventListener('click', () => {
      container.appendChild(template.content.cloneNode(true));
    });
    container.addEventListener('click', (event) => {
      const button = event.target.closest('.remove-line');
      if (!button) return;
      const lines = container.querySelectorAll('[data-order-line]');
      if (lines.length <= 1) {
        const line = button.closest('[data-order-line]');
        line.querySelectorAll('select').forEach((el) => { el.selectedIndex = 0; });
        line.querySelectorAll('input[type="number"]').forEach((el) => { el.value = '1'; });
        const itemId = line.querySelector('input[name="item_id[]"]');
        if (itemId) itemId.value = '';
        return;
      }
      button.closest('[data-order-line]').remove();
    });
  }

  setupLineEditor('new-order-items', 'new-item-template', 'add-new-item');
  setupLineEditor('existing-order-items', 'edit-item-template', 'add-edit-item');
})();
