import type { Metadata } from "next";
import { AlbumView } from "@/components/CatalogPages";

export const metadata: Metadata = { title: "Album" };

export default async function AlbumPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <AlbumView albumId={id} />;
}
