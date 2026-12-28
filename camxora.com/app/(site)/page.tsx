import Link from "next/link";
import { Icon } from "@/components/Icon";
import { HomeShelves } from "@/components/CatalogPages";

export default function HomePage() {
  return (
    <>
      <section className="hero">
        <img className="hero-img" src="/hero.png" alt="Singer with headphones in neon light" />
        <div className="hero-copy">
          <div className="eyebrow">AI Music Platform</div>
          <h1>
            Create. Discover.
            <br />
            Enjoy <span>AI Music.</span>
          </h1>
          <p>
            Generate original songs, explore amazing AI music, and join a global
            community of creators.
          </p>
          <div className="hero-actions">
            <Link className="btn btn-primary" href="/discover">
              <Icon name="fa-play" /> Start listening
            </Link>
            <Link className="btn btn-ghost" href="/create">
              <Icon name="fa-plus" /> Create a song
            </Link>
          </div>
          <Link className="hero-listen" href="/charts">
            <span className="dot" /> See what people <b>play most</b>
            <Icon name="fa-arrow-right" />
          </Link>
        </div>

        <div className="quick">
          <Link href="/create">
            <span className="q-icon">
              <Icon name="fa-file-lines" />
            </span>
            <span className="q-text">
              <strong>Text to Song</strong>
              <span>lyrics to music</span>
            </span>
            <Icon name="fa-arrow-right" className="arrow" />
          </Link>
          <Link href="/create">
            <span className="q-icon">
              <Icon name="fa-comment-dots" />
            </span>
            <span className="q-text">
              <strong>Lyrics to Song</strong>
              <span>turn your lyrics</span>
            </span>
            <Icon name="fa-arrow-right" className="arrow" />
          </Link>
          <Link href="/create">
            <span className="q-icon">
              <Icon name="fa-wand-magic-sparkles" />
            </span>
            <span className="q-text">
              <strong>Style Remix</strong>
              <span>reimagine songs</span>
            </span>
            <Icon name="fa-arrow-right" className="arrow" />
          </Link>
          <Link href="/create">
            <span className="q-icon">
              <Icon name="fa-microphone" />
            </span>
            <span className="q-text">
              <strong>Vocal Generate</strong>
              <span>AI vocal model</span>
            </span>
            <Icon name="fa-arrow-right" className="arrow" />
          </Link>
        </div>
      </section>

      <HomeShelves />

      <section className="why-band" id="why-switch">
        <div className="why-band-copy">
          <div className="eyebrow">Why Camxora</div>
          <h2>No camera. No face. Your music, finished.</h2>
          <p>
            One account, one credit balance, and one workflow for lyrics, music,
            artwork, and video. Camxora keeps the tools out of your way so you can
            release more.
          </p>
          <div className="why-band-points">
            <span><Icon name="fa-check" /> Dual-channel ready</span>
            <span><Icon name="fa-check" /> Credits only — no subscription</span>
            <span><Icon name="fa-check" /> Export YouTube-ready MP4s</span>
          </div>
          <div className="page-actions" style={{ marginTop: 18 }}>
            <Link className="btn btn-primary" href="/features">See features</Link>
            <Link className="btn btn-ghost" href="/download">Download the app</Link>
          </div>
        </div>
        <div className="why-band-art">
          <img src="/hero.png" alt="Camxora creator" />
        </div>
      </section>

      <section className="home-cta">
        <img src="/hero.png" alt="" />
        <div className="copy">
          <div className="eyebrow">Start free</div>
          <h2>Your next song is one prompt away.</h2>
          <p>
            Listen to what Cambodia is making, then make something of your own. No
            subscription — buy credits only when you create.
          </p>
          <div className="page-actions">
            <Link className="btn btn-primary" href="/create">
              Create a song <Icon name="fa-arrow-right" />
            </Link>
            <Link className="btn btn-ghost" href="/pricing">
              See credits
            </Link>
          </div>
        </div>
      </section>
    </>
  );
}
