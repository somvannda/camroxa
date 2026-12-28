import type { Metadata } from "next";
import { AlbumsView } from "@/components/CatalogPages";

export const metadata: Metadata = { title: "Albums" };

export default function AlbumsPage() {
  return <AlbumsView />;
}
