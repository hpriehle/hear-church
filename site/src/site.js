// What the whole site links to. Only pages that are live belong here: a link to a page that isn't live is a 404.
// Each top-level path must also be in SITE_PAGES in app/hear/db.py (pages of this site) or RESERVED_SLUGS there (the
// hub's own pages, like /start and /account), so no congregation can take it.
export const NAV = [
  { href: "/how-it-works", label: "How it works" },
  { href: "/setup", label: "Setup" },
  { href: "/pricing", label: "Pricing" },
  { href: "/blog", label: "Blog" },
  { href: "/account", label: "Sign in" },
];

// The header's primary button: sign up on the hub (hearchurch.com/start, web/account/start.html).
export const CTA = { href: "/start", label: "Get started" };

export const FOOTER = [
  { href: "/", label: "Hear Church" },
  { href: "/how-it-works", label: "How it works" },
  { href: "/setup", label: "Setup guide" },
  { href: "/pricing", label: "Pricing" },
  { href: "/blog", label: "Blog" },
  { href: "/features", label: "Features" },
  { href: "/faq", label: "Questions" },
  { href: "/languages", label: "Languages" },
  { href: "/lds", label: "For Latter-day Saint wards" },
  { href: "/multilingual", label: "For multilingual congregations" },
  { href: "/small-churches", label: "For small churches" },
  { href: "/start", label: "Get started" },
  { href: "/account", label: "Sign in" },
  { href: "/download", label: "Download for Mac or Windows" },
  { href: "/listen", label: "Find your congregation" },
];

// The app as schema.org sees it, on / and /features. Its prices must match pricing.astro.
export const APP_SCHEMA = {
  "@context": "https://schema.org",
  "@type": "SoftwareApplication",
  name: "Hear Church",
  applicationCategory: "MultimediaApplication",
  operatingSystem: "macOS 14 or later (Apple silicon or Intel), Windows 10 (1809 or later) or Windows 11 (x64)",
  description: "Live translation for church meetings. A Mac translates the service as it's spoken, and listeners follow along on their own phones with captions and a spoken voice.",
  url: "https://hearchurch.com/",
  downloadUrl: "https://hearchurch.com/download",
  offers: { "@type": "AggregateOffer", lowPrice: "0", highPrice: "250.00", priceCurrency: "USD", offerCount: 5,
            url: "https://hearchurch.com/pricing",
            description: "14 days free for new churches, up to 20 language-hours, no card needed. Then one free language-hour every month, unlimited listeners. Prepaid bundles: $20 for 4 hours, $50 for 11, $100 for 25, $250 for 70." },
};
