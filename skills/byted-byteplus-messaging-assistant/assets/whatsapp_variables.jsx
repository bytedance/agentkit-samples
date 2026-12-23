/* global React, arco */
import {EditorIcon} from "./whatsapp_icons.jsx";
const {Button, Modal, Popover, Tooltip} = arco;
const t = (...args) => window.messagingI18n.translate(...args);

// 页眉和正文共用变量弹层；仅明确删除时调整正文和示例编号。
export function VariableTools({field, ids, limit, locked, allowReuse, insert, remove}) {
  const [open, setOpen] = React.useState(false);
  const [removing, setRemoving] = React.useState(null);
  const add = () => {
    const id = Array.from({length: limit}, (_, index) => index + 1).find(id => !ids.includes(id));
    if (id === undefined || locked) return;
    insert("{{" + id + "}}");
    setOpen(false);
  };
  const content = <div className="wa-variable-panel" id={"variables-" + field}>
    <h3>{t("添加变量")}</h3>
    <div className="wa-variable-list">
      {ids.map(id => <span key={id} className="wa-variable-tag">
        <Button id={"reuse-" + field + "-" + id} size="small" type="text"
          disabled={locked || !allowReuse} aria-label={t("复用变量") + " " + id}
          onMouseDown={event => event.preventDefault()}
          onClick={() => { insert("{{" + id + "}}"); setOpen(false); }}>{"{{" + id + "}}"}</Button>
        <Tooltip content={t("删除变量") + " " + id}>
          <Button id={"remove-" + field + "-" + id} size="small" type="text"
            disabled={locked} aria-label={t("删除变量") + " " + id} icon={<EditorIcon name="delete" />}
            onClick={() => { setOpen(false); setRemoving(id); }} />
        </Tooltip>
      </span>)}
      {ids.length < limit && <Button id={"new-" + field + "-variable"} className="wa-new-variable-button"
        type="text" size="small"
        disabled={locked} icon={<EditorIcon name="plus" />}
        onMouseDown={event => event.preventDefault()} onClick={add}>{t("新增变量")}</Button>}
    </div>
  </div>;
  return <>
    <Popover trigger="click" position="tr" popupVisible={open && !locked}
      onVisibleChange={visible => setOpen(visible)} content={content}>
      <Button type="text" size="small" icon={<EditorIcon name="plus" />}
        disabled={locked} id={"add-" + field + "-variable"} aria-expanded={open && !locked}
        onMouseDown={event => event.preventDefault()}>{t("添加变量")}</Button>
    </Popover>
    {removing !== null && <Modal visible title={t("删除变量")} maskClosable={false}
      okText={t("删除")} cancelText={t("取消")} onCancel={() => setRemoving(null)}
      onOk={() => { remove(removing); setRemoving(null); }}>
      {t("将删除此变量的所有引用和示例，并调整后续变量编号，确认删除吗？")} {"{{" + removing + "}}"}
    </Modal>}
  </>;
}
