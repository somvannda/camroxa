import type { MetadataRoute } from "next";

export default function robots(): MetadataRoute.Robots {
  if (process.env.NEXT_PUBLIC_CAMXORA_ENV === "sandbox") {
    return { rules: [{ userAgent: "*", disallow: "/" }] };
  }
  return {
    rules: [
      {
        userAgent: "*",
        allow: "/",
        disallow: [
          "/account",
          "/library",
          "/create",
          "/checkout",
          "/notifications",
          "/invite",
          "/redeem",
          "/artist-dashboard",
        ],
      },
    ],
    sitemap: "https://camxora.com/sitemap.xml",
    host: "https://camxora.com",
  };
}
