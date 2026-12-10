// Modot 统一品牌徽标（B 档：橙底 + 实心黑圆 + 实心白圆，与 docs/images/modot-mark.svg 及 desktop/icons 保持一致）。
export function ModotBrandMark({ framed = false, className }: { framed?: boolean; className?: string }) {
  if (framed) {
    return (
      <svg
        className={className}
        viewBox="0 0 64 64"
        width="100%"
        height="100%"
        aria-hidden="true"
        style={{ display: "block" }}
      >
        <rect x="2" y="2" width="60" height="60" rx="15" fill="#FF7A1A" />
        <circle cx="32" cy="32" r="24" fill="#14131A" />
        <circle cx="32" cy="32" r="13.5" fill="#FFFFFF" />
      </svg>
    );
  }
  return (
    <svg
      className={className}
      viewBox="0 0 60 60"
      width="100%"
      height="100%"
      aria-hidden="true"
      style={{ display: "block" }}
    >
      <circle cx="30" cy="30" r="24" fill="#14131A" />
      <circle cx="30" cy="30" r="13.5" fill="#FFFFFF" />
    </svg>
  );
}
