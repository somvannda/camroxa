import type { Metadata } from "next";
import { GenreView } from "@/components/CatalogPages";

export const metadata: Metadata = { title: "Genre" };

export default async function GenrePage({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  return <GenreView slug={slug} />;
}
