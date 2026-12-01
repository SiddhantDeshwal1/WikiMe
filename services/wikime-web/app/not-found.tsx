import Link from 'next/link';

export default function NotFound() {
  return (
    <div className="min-h-screen flex flex-col items-center justify-center bg-[#000000] text-[#EDEDED] p-4">
      <h2 className="text-xl font-medium mb-2">404 - Page Not Found</h2>
      <p className="text-sm text-[#B4B4B4] mb-4">Could not find requested resource</p>
      <Link
        href="/login"
        className="text-sm text-[#EDEDED] underline hover:text-white transition-colors"
      >
        Return to Sign In
      </Link>
    </div>
  );
}
