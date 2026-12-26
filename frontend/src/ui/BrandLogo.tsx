type BrandLogoProps = {
  className?: string
  /** CSS length for rendered width (height follows aspect ratio). */
  width?: string
  /** Optional fixed height instead of width-based sizing. */
  height?: string
}

const LOGO_1X = '/logo-header.png'
const LOGO_2X = '/logo-header@2x.png'
const LOGO_WEBP_1X = '/logo-header.webp'
const LOGO_WEBP_2X = '/logo-header@2x.webp'

export function BrandLogo({ className, width, height }: BrandLogoProps) {
  const style = {
    width: width || undefined,
    height: height || undefined,
  }

  return (
    <picture>
      <source
        type="image/webp"
        srcSet={`${LOGO_WEBP_1X} 1x, ${LOGO_WEBP_2X} 2x`}
      />
      <img
        className={className}
        src={LOGO_1X}
        srcSet={`${LOGO_1X} 1x, ${LOGO_2X} 2x`}
        sizes="(max-width: 640px) 160px, 220px"
        alt="CORE FIGHTER"
        width={1075}
        height={311}
        decoding="async"
        style={style}
      />
    </picture>
  )
}

export function LoginLogo() {
  return (
    <picture className="cf-login__logo-wrap">
      <source
        type="image/webp"
        srcSet="/logo-login.webp 1x, /logo-login@2x.webp 2x"
      />
      <img
        className="cf-login__logo"
        src="/logo-login.png"
        srcSet="/logo-login.png 1x, /logo-login@2x.png 2x"
        sizes="(max-width: 640px) 280px, 400px"
        alt="CORE FIGHTER"
        width={1075}
        height={311}
        decoding="async"
      />
    </picture>
  )
}
