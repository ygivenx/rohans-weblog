"""
Weekly real-artist public-domain museum plate gallery for The Morning Digest.

Rotates once every week (every Monday), grouped into 4-week Artist-in-Residence
months starting with Gustav Klimt — whose *Church in Cassone* (1913) is also the
site's color palette.
"""

from datetime import date

# Anchor Monday for Week 1 (Gustav Klimt — Church in Cassone)
GALLERY_EPOCH = date(2026, 11, 23)

ARTWORK_CATALOG = (
    # ---- Residency I: Gustav Klimt (Weeks 1–4) ----
    {
        "slug": "klimt-church-in-cassone",
        "artist": "Gustav Klimt",
        "artist_dates": "1862–1918",
        "residency": "Gustav Klimt",
        "week_in_residency": 1,
        "title": "Church in Cassone (Landscape with Cypresses)",
        "year": "1913",
        "medium": "Oil on canvas",
        "collection": "Private collection · Painted on Lake Garda, Italy",
        "note": (
            "Painted through opera glasses from the far shore of Lake Garda, compressing "
            "limestone walls, cypress needles, and ochre roofs into a flat mosaic — the "
            "very palette behind this site."
        ),
        "static_path": "blog/art/plates/klimt-church-in-cassone.webp",
        "width": 960,
        "height": 929,
        "orientation": "square",
        "license": "Public domain",
    },
    {
        "slug": "klimt-the-kiss",
        "artist": "Gustav Klimt",
        "artist_dates": "1862–1918",
        "residency": "Gustav Klimt",
        "week_in_residency": 2,
        "title": "The Kiss (Der Kuss)",
        "year": "1907–1908",
        "medium": "Oil and gold leaf on canvas",
        "collection": "Österreichische Galerie Belvedere, Vienna",
        "note": (
            "The high-water mark of Klimt's Golden Phase: real gold, silver, and platinum "
            "leaf fuse Byzantine icon geometry with Vienna Secession intimacy."
        ),
        "static_path": "blog/art/plates/klimt-the-kiss.webp",
        "width": 956,
        "height": 960,
        "orientation": "square",
        "license": "Public domain",
    },
    {
        "slug": "klimt-farm-garden-sunflowers",
        "artist": "Gustav Klimt",
        "artist_dates": "1862–1918",
        "residency": "Gustav Klimt",
        "week_in_residency": 3,
        "title": "Farm Garden with Sunflowers (Bauerngarten mit Sonnenblumen)",
        "year": "1907",
        "medium": "Oil on canvas",
        "collection": "Österreichische Galerie Belvedere, Vienna",
        "note": (
            "Painted during Klimt's summers on Lake Attersee: no sky, no horizon, just a "
            "dense tapestry of poppies, zinnias, and towering sunflowers pressed to the "
            "picture plane."
        ),
        "static_path": "blog/art/plates/klimt-farm-garden-sunflowers.webp",
        "width": 947,
        "height": 960,
        "orientation": "square",
        "license": "Public domain",
    },
    {
        "slug": "klimt-schloss-kammer",
        "artist": "Gustav Klimt",
        "artist_dates": "1862–1918",
        "residency": "Gustav Klimt",
        "week_in_residency": 4,
        "title": "Avenue in the Park of Schloss Kammer",
        "year": "1912",
        "medium": "Oil on canvas",
        "collection": "Österreichische Galerie Belvedere, Vienna",
        "note": (
            "Twisting chestnut boughs form a cathedral nave in cobalt and emerald, "
            "opening onto a single warm square of sunlit Austrian ochre."
        ),
        "static_path": "blog/art/plates/klimt-schloss-kammer.webp",
        "width": 959,
        "height": 960,
        "orientation": "square",
        "license": "Public domain",
    },
    # ---- Residency II: Claude Monet (Weeks 5–8) ----
    {
        "slug": "monet-impression-sunrise",
        "artist": "Claude Monet",
        "artist_dates": "1840–1926",
        "residency": "Claude Monet",
        "week_in_residency": 1,
        "title": "Impression, Sunrise (Impression, soleil levant)",
        "year": "1872",
        "medium": "Oil on canvas",
        "collection": "Musée Marmottan Monet, Paris",
        "note": (
            "Painted from a hotel window over Le Havre harbor in a single morning; its "
            "title accidentally christened Impressionism when a hostile critic mocked it."
        ),
        "static_path": "blog/art/plates/monet-impression-sunrise.webp",
        "width": 960,
        "height": 744,
        "orientation": "landscape",
        "license": "Public domain",
    },
    {
        "slug": "monet-san-giorgio-maggiore",
        "artist": "Claude Monet",
        "artist_dates": "1840–1926",
        "residency": "Claude Monet",
        "week_in_residency": 2,
        "title": "San Giorgio Maggiore at Dusk",
        "year": "1908",
        "medium": "Oil on canvas",
        "collection": "National Museum Cardiff",
        "note": (
            "Monet swore Venice was 'too beautiful to be painted' — then spent two months "
            "dissolving Palladio's bell tower into molten gold and violet lagoon reflections."
        ),
        "static_path": "blog/art/plates/monet-san-giorgio-maggiore.webp",
        "width": 960,
        "height": 680,
        "orientation": "landscape",
        "license": "Public domain",
    },
    {
        "slug": "monet-woman-with-parasol",
        "artist": "Claude Monet",
        "artist_dates": "1840–1926",
        "residency": "Claude Monet",
        "week_in_residency": 3,
        "title": "Woman with a Parasol — Madame Monet and Her Son",
        "year": "1875",
        "medium": "Oil on canvas",
        "collection": "National Gallery of Art, Washington, D.C.",
        "note": (
            "Low horizon, wind-whipped veil, and cool green shadow reflected off grass "
            "onto white muslin — an entire summer breeze caught in rapid strokes."
        ),
        "static_path": "blog/art/plates/monet-woman-with-parasol.webp",
        "width": 774,
        "height": 960,
        "orientation": "portrait",
        "license": "Public domain",
    },
    {
        "slug": "monet-bridge-water-lilies",
        "artist": "Claude Monet",
        "artist_dates": "1840–1926",
        "residency": "Claude Monet",
        "week_in_residency": 4,
        "title": "Bridge over a Pond of Water Lilies",
        "year": "1899",
        "medium": "Oil on canvas",
        "collection": "The Metropolitan Museum of Art, New York",
        "note": (
            "Monet diverted a brook at Giverny to build this Japanese footbridge himself, "
            "then painted its shifting green reflections twelve times in a single summer."
        ),
        "static_path": "blog/art/plates/monet-bridge-water-lilies.webp",
        "width": 764,
        "height": 960,
        "orientation": "portrait",
        "license": "Public domain",
    },
    # ---- Residency III: Vincent van Gogh (Weeks 9–12) ----
    {
        "slug": "vangogh-almond-blossom",
        "artist": "Vincent van Gogh",
        "artist_dates": "1853–1890",
        "residency": "Vincent van Gogh",
        "week_in_residency": 1,
        "title": "Almond Blossom",
        "year": "1890",
        "medium": "Oil on canvas",
        "collection": "Van Gogh Museum, Amsterdam",
        "note": (
            "Painted as a birth gift for his brother Theo's newborn son: dark outlined "
            "branches inspired by Japanese woodblocks set against luminous turquoise sky."
        ),
        "static_path": "blog/art/plates/vangogh-almond-blossom.webp",
        "width": 960,
        "height": 758,
        "orientation": "landscape",
        "license": "Public domain",
    },
    {
        "slug": "vangogh-starry-night",
        "artist": "Vincent van Gogh",
        "artist_dates": "1853–1890",
        "residency": "Vincent van Gogh",
        "week_in_residency": 2,
        "title": "The Starry Night",
        "year": "1889",
        "medium": "Oil on canvas",
        "collection": "Museum of Modern Art, New York",
        "note": (
            "Painted from memory by day in Saint-Rémy: fluid-dynamics physicists later "
            "found its swirling luminance eddies mirror real Kolmogorov turbulence."
        ),
        "static_path": "blog/art/plates/vangogh-starry-night.webp",
        "width": 960,
        "height": 741,
        "orientation": "landscape",
        "license": "Public domain",
    },
    {
        "slug": "vangogh-wheatfield-cypresses",
        "artist": "Vincent van Gogh",
        "artist_dates": "1853–1890",
        "residency": "Vincent van Gogh",
        "week_in_residency": 3,
        "title": "Wheat Field with Cypresses",
        "year": "1889",
        "medium": "Oil on canvas",
        "collection": "The Metropolitan Museum of Art, New York",
        "note": (
            "Dark Provençal cypresses rise like flames through golden wheat and rolling "
            "Alpilles clouds — one of Van Gogh's own favorite summer canvases."
        ),
        "static_path": "blog/art/plates/vangogh-wheatfield-cypresses.webp",
        "width": 960,
        "height": 752,
        "orientation": "landscape",
        "license": "Public domain",
    },
    {
        "slug": "vangogh-irises",
        "artist": "Vincent van Gogh",
        "artist_dates": "1853–1890",
        "residency": "Vincent van Gogh",
        "week_in_residency": 4,
        "title": "Irises",
        "year": "1889",
        "medium": "Oil on canvas",
        "collection": "J. Paul Getty Museum, Los Angeles",
        "note": (
            "Van Gogh called this asylum-garden study 'the lightning conductor for my "
            "illness' — one lone white iris anchoring a riot of violet petals."
        ),
        "static_path": "blog/art/plates/vangogh-irises.webp",
        "width": 960,
        "height": 733,
        "orientation": "landscape",
        "license": "Public domain",
    },
    # ---- Residency IV: Edo Woodblock Masters — Hokusai & Hiroshige (Weeks 13–16) ----
    {
        "slug": "hokusai-great-wave",
        "artist": "Katsushika Hokusai",
        "artist_dates": "1760–1849",
        "residency": "Edo Woodblock Masters",
        "week_in_residency": 1,
        "title": "Under the Wave off Kanagawa (The Great Wave)",
        "year": "c. 1831",
        "medium": "Polychrome woodblock print (nishiki-e)",
        "collection": "The Metropolitan Museum of Art, New York",
        "note": (
            "Newly imported Prussian blue pigment gave Hokusai a depth Edo prints had "
            "never seen, framing tiny Mount Fuji beneath a claw of breaking sea foam."
        ),
        "static_path": "blog/art/plates/hokusai-great-wave.webp",
        "width": 960,
        "height": 656,
        "orientation": "landscape",
        "license": "Public domain",
    },
    {
        "slug": "hokusai-red-fuji",
        "artist": "Katsushika Hokusai",
        "artist_dates": "1760–1849",
        "residency": "Edo Woodblock Masters",
        "week_in_residency": 2,
        "title": "Fine Wind, Clear Morning (Red Fuji)",
        "year": "c. 1830–1832",
        "medium": "Polychrome woodblock print (nishiki-e)",
        "collection": "The Metropolitan Museum of Art, New York",
        "note": (
            "Radical minimalism in three colors: early-autumn sunrise turns Fuji's cone "
            "brick red against mackerel clouds and deep indigo sky."
        ),
        "static_path": "blog/art/plates/hokusai-red-fuji.webp",
        "width": 960,
        "height": 662,
        "orientation": "landscape",
        "license": "Public domain",
    },
    {
        "slug": "hiroshige-sudden-shower",
        "artist": "Utagawa Hiroshige",
        "artist_dates": "1797–1858",
        "residency": "Edo Woodblock Masters",
        "week_in_residency": 3,
        "title": "Sudden Shower over Shin-Ōhashi Bridge and Atake",
        "year": "1857",
        "medium": "Polychrome woodblock print (nishiki-e)",
        "collection": "Brooklyn Museum · One Hundred Famous Views of Edo",
        "note": (
            "Two cross-carved rain blocks create a sudden downpour across Sumida River; "
            "Van Gogh admired this print so fiercely he copied it in oil."
        ),
        "static_path": "blog/art/plates/hiroshige-sudden-shower.webp",
        "width": 633,
        "height": 960,
        "orientation": "portrait",
        "license": "Public domain",
    },
    {
        "slug": "hiroshige-plum-estate",
        "artist": "Utagawa Hiroshige",
        "artist_dates": "1797–1858",
        "residency": "Edo Woodblock Masters",
        "week_in_residency": 4,
        "title": "Plum Estate, Kameido (Kameido umeyashiki)",
        "year": "1857",
        "medium": "Polychrome woodblock print (nishiki-e)",
        "collection": "Rijksmuseum, Amsterdam · One Hundred Famous Views of Edo",
        "note": (
            "An ancient 'Sleeping Dragon' plum tree fills the entire foreground like a "
            "calligraphic screen, pushing strollers into the distant garden behind it."
        ),
        "static_path": "blog/art/plates/hiroshige-plum-estate.webp",
        "width": 652,
        "height": 960,
        "orientation": "portrait",
        "license": "Public domain",
    },
)


def get_featured_artwork(for_date=None):
    """
    Return the weekly featured public-domain artwork for `for_date`.

    Advances every Monday relative to GALLERY_EPOCH so Week 1 opens with
    Gustav Klimt's *Church in Cassone* (1913).
    """
    if for_date is None:
        target = date.today()
    elif isinstance(for_date, str):
        target = date.fromisoformat(for_date[:10])
    else:
        target = for_date

    week_index = (target - GALLERY_EPOCH).days // 7
    item = ARTWORK_CATALOG[week_index % len(ARTWORK_CATALOG)]
    return dict(item)
