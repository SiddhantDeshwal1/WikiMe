import Link from 'next/link';

export default function NotFound() {
  return (
    <div className="min-h-screen flex flex-col items-center justify-center bg-[#141415] text-[#EDEDED] p-6">
      <p className="font-mono text-xs text-[#85858B] tabular-nums mb-2">404</p>
      <h1 className="text-[28px] leading-[1.15] font-medium text-[#EDEDED] mb-2">
        Page not found
      </h1>
      <p className="text-sm text-[#A1A1A6] mb-6">
        The requested index route does not exist
      </p>
      <Link
        href="/login"
        className="h-9 px-4 inline-flex items-center rounded-lg bg-[#232325] border border-[#EDEDED]/[0.08] text-sm font-medium text-[#EDEDED] hover:bg-[#2C2C2F] transition-[background-color,border-color] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]"
      >
        Return to sign in
      </Link>
    </div>
  );
}
