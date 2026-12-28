import type { Metadata } from "next";
import Link from "next/link";
import { ArtistsShelf } from "@/components/CatalogPages";
import { Icon } from "@/components/Icon";

export const metadata: Metadata = {
  title: "Community",
};

const guidelines = [
  {
    title: "Credit the people who made it",
    body: "If you remix a track, name the original creator and link back to their profile.",
  },
  {
    title: "Keep feedback useful",
    body: "Tell creators what worked and what could be stronger. No drive-by negativity.",
  },
  {
    title: "Share your process",
    body: "Prompts, styles, and behind-the-scenes notes help the next creator make something better.",
  },
];

export default function CommunityPage() {
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <div className="eyebrow">People</div>
          <h1>Community</h1>
          <p>
            Meet the creators who publish on Camxora and listen to their music.
          </p>
        </div>
        <Link className="btn btn-primary" href="/create">
          <Icon name="fa-plus" /> Share a track
        </Link>
      </div>

      <div className="sec-head">
        <h2>Creators</h2>
        <Link href="/discover">Explore more</Link>
      </div>
      <ArtistsShelf />

      <section className="panel community-guidelines" id="guidelines">
        <div className="sec-head">
          <h2>How we make music together</h2>
        </div>
        <div className="community-guideline-grid">
          {guidelines.map((item) => (
            <article key={item.title}>
              <span className="community-guideline-icon">
                <Icon name="fa-check" />
              </span>
              <div>
                <h3>{item.title}</h3>
                <p>{item.body}</p>
              </div>
            </article>
          ))}
        </div>
      </section>
    </div>
  );
}
