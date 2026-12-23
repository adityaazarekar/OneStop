"use client";

import * as React from "react";
import { X } from "lucide-react";

export interface SheetProps {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  children: React.ReactNode;
}

/** A panel over the page: from the bottom on a phone, in the middle on a computer. */
export function Sheet({ open, onClose, title, description, children }: SheetProps) {
  const ref = React.useRef<HTMLDialogElement>(null);
  React.useEffect(() => {
    const d = ref.current;
    if (open && !d?.open) d?.showModal();
    if (!open && d?.open) d.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      aria-label={title}
      onClose={onClose}
      onClick={(e) => e.target === e.currentTarget && onClose()}
      className="sheet m-0 !mx-auto !mt-auto max-h-[88dvh] w-full max-w-[460px] overflow-hidden rounded-t-[28px] bg-surface p-0 text-text shadow-popover sm:!my-auto sm:rounded-[28px]"
    >
      <div className="flex max-h-[88dvh] flex-col">
        <div className="flex items-start justify-between gap-3 px-6 pb-3 pt-6">
          <div>
            <h2 className="text-[22px] font-semibold leading-tight tracking-[-0.02em]">{title}</h2>
            {description && <p className="mt-1 text-[14px] text-muted">{description}</p>}
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="press -mr-2 -mt-2 flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-surface-2 text-muted hover:text-text">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-6 pb-6">{children}</div>
      </div>
    </dialog>
  );
}
