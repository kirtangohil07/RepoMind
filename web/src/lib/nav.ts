'use client';
/**
 * Navigation indirection. Screens import routing primitives from here (never from next/* directly) so the same
 * components can be exercised in the browser test harness, which swaps this module for a tiny hash router.
 */
export { default as Link } from 'next/link';
export { useRouter, useParams, usePathname, useSearchParams } from 'next/navigation';
