import Link from "next/link";
import type { Metadata } from "next";
import { DiscoverShelves } from "@/components/CatalogPages";
import { Icon } from "@/components/Icon";

export const metadata: Metadata = {
  title: "Discover",
};

export default function DiscoverPage() {
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <div className="eyebrow">Browse</div>
          <h1>Discover</h1>
          <p>New songs, albums, playlists and artists published on Camxora.</p>
        </div>
        <Link className="btn btn-primary" href="/create">
          Create a song <Icon name="fa-arrow-right" />
        </Link>
      </div>
      <DiscoverShelves />
    </div>
  );
}
