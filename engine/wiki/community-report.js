/* Reporting a published team stays frontend-first: without a backend it degrades to a notice. */
(() => {
  'use strict';
  const C = window.WFCommunity;
  if (!C) return;
  const reasons = ['内容违规', '阵容无法使用', '与标题或说明不符', '重复或广告', '其他'];
  C.openReport = (item, ui) => {
    const {el} = ui, modal = C.dialog(`举报「${item.title}」`, ui), host = modal.element;
    const intro = el('p', 'community-status', '举报会提交给管理员人工复核；同一队伍被多次举报后会先隐藏待审。');
    const reasonField = el('label', 'community-field', '举报原因');
    const select = el('select');
    reasons.forEach((reason) => {const option = el('option', '', reason); option.value = reason; select.append(option);});
    reasonField.append(select);
    const detailField = el('label', 'community-field', '补充说明（选填）');
    const area = el('textarea'); area.maxLength = 400; area.rows = 3;
    area.placeholder = '可以写下问题出在哪里，方便管理员复核。';
    detailField.append(area);
    const submit = el('button', 'primary-button', '提交举报'); submit.type = 'button';
    const status = el('p', 'community-status'); status.setAttribute('role', 'status');
    host.append(intro, reasonField, detailField, submit, status);
    let busy = false, done = false;
    submit.addEventListener('click', async () => {
      if (busy || done) return;
      busy = true; submit.disabled = true; status.textContent = '正在提交举报…';
      try {
        await C.client.request('/reports', {teamId: item.id, reason: select.value, detail: area.value.trim()});
        done = true; submit.hidden = true; area.disabled = select.disabled = true;
        status.textContent = '已收到举报，管理员会尽快处理。';
      } catch (error) {
        if ([404, 405, 501].includes(error.status)) status.textContent = '此站暂未启用举报通道，请联系管理员手动处理。';
        else if (error.status === 401 || error.status === 403) status.textContent = '请先登录后再举报。';
        else status.textContent = C.message(error);
      } finally {
        busy = false; if (!done) submit.disabled = false;
      }
    });
  };
  C.reportButton = (host, item, ui) => {
    if (!host || !item?.id) return null;
    const button = ui.el('button', 'secondary-button community-report-button', '举报');
    button.type = 'button';
    button.setAttribute('aria-label', `举报队伍：${item.title}`);
    button.addEventListener('click', () => C.openReport(item, ui));
    host.append(button);
    return button;
  };
})();
