export function FabbyLogo({ size = 32 }: { size?: number }) {
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img src="/fabby.svg" alt="" aria-hidden="true" width={size} height={size}
      style={{ display: "block", flexShrink: 0 }} />
  );
}
