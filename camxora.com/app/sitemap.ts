import type { MetadataRoute } from "next";

const BASE_URL = "https://camxora.com";

export default function sitemap(): MetadataRoute.Sitemap {
  const now = new Date();
  const staticRoutes = [
    "",
    "/discover",
    "/albums",
    "/charts",
    "/community",
    "/studio",
    "/developers",
    "/pricing",
    "/about",
    "/blog",
    "/changelog",
    "/contact",
    "/support",
    "/legal",
    "/features",
    "/services",
    "/download",
    "/artist-program",
    "/publish",
    "/search",
    "/google-api",
    "/privacy",
    "/terms",
    "/cookies",
    "/copyright",
    "/acceptable-use",
    "/data-deletion",
  ];

  return staticRoutes.map((route) => ({
    url: `${BASE_URL}${route || "/"}`,
    lastModified: now,
    changeFrequency: route === "" ? "daily" : "weekly",
    priority: route === "" ? 1 : route.startsWith("/pricing") ? 0.9 : 0.7,
  }));
}
