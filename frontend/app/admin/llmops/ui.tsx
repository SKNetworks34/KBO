import type { ReactNode } from "react";
import styles from "./page.module.css";

// Horizontally scrolling table, keyboard-reachable like the /admin member table.
export function Table({ label, children }: { label: string; children: ReactNode }) {
  return <div className={styles.table} role="region" aria-label={label} tabIndex={0}><table>{children}</table></div>;
}
