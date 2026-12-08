import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { PageHeader } from "./PageHeader";

export interface PageFrameProps {
  title: string;
  meta?: ReactNode;
  /** Optional leading icon tile rendered before the page title. */
  titleIcon?: LucideIcon;
  /** Optional leading adornment rendered before the title block. */
  leadingAdornment?: ReactNode;
  titleAdornment?: ReactNode;
  subtitle?: ReactNode;
  eyebrow?: ReactNode;
  actions?: ReactNode;
  state?: ReactNode;
  hideCopy?: boolean;
  headerClassName?: string;
  className?: string;
  children: ReactNode;
}

export function PageFrame({ title, meta, titleIcon, leadingAdornment, titleAdornment, subtitle, eyebrow, actions, state, hideCopy, headerClassName, className, children }: PageFrameProps) {
  return (
    <main className={`page-frame${className ? ` ${className}` : ""}`}>
      <div className="page-frame__titlebar">
        <PageHeader
          title={title}
          meta={meta}
          titleIcon={titleIcon}
          leadingAdornment={leadingAdornment}
          titleAdornment={titleAdornment}
          subtitle={subtitle}
          eyebrow={eyebrow}
          actions={actions}
          hideCopy={hideCopy}
          headerClassName={headerClassName}
        />
      </div>
      {state ? <div className="page-frame__banner">{state}</div> : null}
      <div className="page-frame__content">{children}</div>
    </main>
  );
}
