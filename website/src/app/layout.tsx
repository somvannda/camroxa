import type { Metadata } from "next";
import { Inter, Outfit } from "next/font/google";
import "./globals.css";
import { Toaster } from "@/components/ui/toaster";
import { getWebsiteBaseUrl } from "@/lib/site-urls";

const fontSans = Inter({
  variable: "--font-sans",
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  display: "swap",
});

const fontDisplay = Outfit({
  variable: "--font-display",
  subsets: ["latin"],
  weight: ["500", "600", "700"],
  display: "swap",
});

export const metadata: Metadata = {
  metadataBase: new URL(getWebsiteBaseUrl()),
  title: {
    default: "Camxora",
    template: "%s | Camxora",
  },
  description:
    "Camxora is the Windows studio for human-led, AI-assisted YouTube music: lyrics, vocals, artwork, video and merge, with a Release Passport that keeps every release payout-eligible.",
  applicationName: "Camxora",
  icons: {
    icon: [
      { url: "/camxora-logo.svg", type: "image/svg+xml" },
      { url: "/favicon.svg", type: "image/svg+xml" },
    ],
    shortcut: ["/camxora-logo.svg"],
    apple: ["/camxora-logo.svg"],
  },
  alternates: {
    canonical: "/",
  },
  openGraph: {
    type: "website",
    url: getWebsiteBaseUrl(),
    siteName: "Camxora",
    title: "Camxora",
    description:
      "Human-led YouTube music in one studio — dual channels, policy-safe releases, and a Release Passport on every track.",
  },
  twitter: {
    card: "summary_large_image",
    title: "Camxora",
    description:
      "Human-led YouTube music in one studio — dual channels, policy-safe releases, and a Release Passport on every track.",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`${fontSans.variable} ${fontDisplay.variable} h-full antialiased dark`}
    >
      <body className="min-h-full flex flex-col font-sans">
        {children}
        <Toaster />
      </body>
    </html>
  );
}
