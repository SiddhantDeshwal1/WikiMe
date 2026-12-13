import localFont from 'next/font/local';
import Link from 'next/link';

const arvo = localFont({
  src: [
    {
      path: '../../app/fonts/arvo-400-latin.woff2',
      weight: '400',
      style: 'normal',
    },
    {
      path: '../../app/fonts/arvo-700-latin.woff2',
      weight: '700',
      style: 'normal',
    },
  ],
  variable: '--font-arvo',
  display: 'swap',
  fallback: ['Georgia', 'serif'],
});

export function NotFound() {
  return (
    <main
      className={`${arvo.variable} font-[family-name:var(--font-arvo)] min-h-screen min-h-[100svh] w-full bg-white text-[#1f2937] flex items-center justify-center py-10 px-4 overflow-x-clip`}
    >
      <section aria-labelledby="not-found-heading" className="w-full max-w-3xl mx-auto text-center">
        <div
          data-testid="not-found-illustration"
          className="h-[400px] w-full bg-contain bg-center bg-no-repeat"
          style={{ backgroundImage: "url('/images/404-caveman.gif')" }}
        >
          <h1
            id="not-found-heading"
            className="text-[80px] leading-none font-normal text-center text-[#1f2937]"
          >
            404
          </h1>
        </div>

        <div className="-mt-[50px]">
          <h2 className="text-2xl sm:text-3xl font-normal text-[#1f2937]">
            Look like you&apos;re lost
          </h2>

          <p className="mt-2 text-base text-[#4b5563]">
            the page you are looking for not available!
          </p>

          <Link
            href="/"
            className="inline-block bg-[#39ac31] hover:bg-[#31982a] text-white font-medium px-5 py-2.5 my-5 rounded-none transition-colors motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#39ac31] focus-visible:ring-offset-2 focus-visible:ring-offset-white"
          >
            Go to Home
          </Link>
        </div>
      </section>
    </main>
  );
}
