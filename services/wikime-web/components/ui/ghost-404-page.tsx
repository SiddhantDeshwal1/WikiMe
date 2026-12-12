import localFont from 'next/font/local';
import Image from 'next/image';
import Link from 'next/link';

const signika = localFont({
  src: '../../app/fonts/signika-700-latin.woff2',
  weight: '700',
  style: 'normal',
  variable: '--font-signika',
  display: 'swap',
  fallback: ['ui-sans-serif', 'system-ui', 'sans-serif'],
});

const dmSans = localFont({
  src: '../../app/fonts/dm-sans-latin.woff2',
  weight: '400 700',
  style: 'normal',
  variable: '--font-dm-sans',
  display: 'swap',
  fallback: ['ui-sans-serif', 'system-ui', '-apple-system', 'sans-serif'],
});

export function NotFound() {
  return (
    <div
      className={`${signika.variable} ${dmSans.variable} min-h-screen min-h-[100svh] w-full flex flex-col items-center justify-center bg-white px-4 py-12 text-[#222222] overflow-x-clip`}
    >
      <div className="wm-404-container w-full max-w-2xl text-center">
        <span className="sr-only">404 — Page not found</span>

        <div
          aria-hidden="true"
          className="mb-8 flex items-center justify-center gap-4 md:mb-12 md:gap-6"
        >
          <span className="wm-404-num-left font-[family-name:var(--font-signika)] text-[80px] leading-none font-bold text-[#606060] select-none md:text-[120px]">
            4
          </span>

          <div className="wm-404-ghost-enter">
            <div className="wm-404-ghost-float">
              <div className="wm-404-ghost-hover">
                <div className="wm-404-ghost-wobble">
                  <Image
                    src="/images/ghost-404.png"
                    alt=""
                    width={120}
                    height={120}
                    priority
                    draggable={false}
                    className="h-20 w-20 object-contain select-none md:h-[120px] md:w-[120px]"
                  />
                </div>
              </div>
            </div>
          </div>

          <span className="wm-404-num-right font-[family-name:var(--font-signika)] text-[80px] leading-none font-bold text-[#606060] select-none md:text-[120px]">
            4
          </span>
        </div>

        <h1
          style={{ animationDelay: '200ms' }}
          className="wm-404-item mb-4 font-[family-name:var(--font-dm-sans)] text-[30px] leading-tight font-bold text-[#606060] select-none md:mb-6 md:text-5xl"
        >
          Boo! Page missing!
        </h1>

        <p
          style={{ animationDelay: '300ms' }}
          className="wm-404-item mb-8 font-[family-name:var(--font-dm-sans)] text-lg text-[#595959] select-none md:mb-12 md:text-xl"
        >
          Whoops! This page must be a ghost — it&apos;s not here!
        </p>

        <div style={{ animationDelay: '400ms' }} className="wm-404-item">
          <Link
            href="/"
            className="wm-404-cta inline-block rounded-full bg-[#222222] px-8 py-3 font-[family-name:var(--font-dm-sans)] text-lg font-medium text-white select-none hover:bg-black focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#222222] focus-visible:ring-offset-2 focus-visible:ring-offset-white"
          >
            Find shelter
          </Link>
        </div>

        <div style={{ animationDelay: '500ms' }} className="wm-404-item mt-10 md:mt-12">
          <details className="mx-auto max-w-md text-center">
            <summary className="inline-flex cursor-pointer list-none items-center justify-center rounded px-1.5 py-0.5 font-[family-name:var(--font-dm-sans)] text-[#595959] underline underline-offset-4 transition-colors hover:text-[#222222] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#222222] focus-visible:ring-offset-2 focus-visible:ring-offset-white select-none [&::-webkit-details-marker]:hidden">
              What means 404?
            </summary>
            <p className="mt-3 font-[family-name:var(--font-dm-sans)] text-sm leading-relaxed text-[#525252]">
              A 404 means this address does not point to an available page. The link may be
              incorrect, or the page may have moved or been removed.
            </p>
          </details>
        </div>
      </div>
    </div>
  );
}
