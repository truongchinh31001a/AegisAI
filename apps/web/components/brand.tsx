import { Shield } from "lucide-react";

export function BrandMark({ className = "" }: { className?: string }) {
  return (
    <span className={`brand-mark ${className}`} aria-hidden="true">
      <Shield strokeWidth={1.7} />
      <span />
    </span>
  );
}
