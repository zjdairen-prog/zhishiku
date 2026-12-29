import { useLayoutEffect, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

export function PreviewOverlay({
  title,
  onClose,
  children,
  actions,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  actions?: ReactNode;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.open = true;
    return () => {
      dialog.close?.();
      document.body.style.overflow = previous;
    };
  }, []);

  return createPortal(
    <dialog
      ref={dialogRef}
      className="preview-overlay"
      aria-modal="true"
      aria-label={title}
      onCancel={onClose}
      onPointerDown={(event) => {
        if (event.target === event.currentTarget && event.button === 0) onClose();
      }}
    >
      <div className="preview-panel">
        <div className="preview-head">
          <strong>{title}</strong>
          <div className="preview-head-actions">
            {actions}
            <button
              type="button"
              className="preview-close"
              onClick={onClose}
              aria-label="关闭预览"
            >
              关闭 ✕
            </button>
          </div>
        </div>
        <div className="preview-body">{children}</div>
      </div>
    </dialog>,
    document.body,
  );
}
