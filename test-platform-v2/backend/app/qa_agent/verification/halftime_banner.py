"""Read-only Web player observations for the Test5 halftime check.

An ad response may be rewritten by the site's image loader. A banner on the player,
the active campaign and advancing live frames are three independent observations.
"""

# Kept as a function so Playwright can sample once or during a bounded observation.
# Never return a DOM fragment, text, source URL, or an identifier from a viewer session.
HALFTIME_BANNER_PROBE = r"""() => {
    const foreground = document.visibilityState === 'visible';
    const players = [...document.querySelectorAll('.roomLiveVideo')];
    const banners = [];
    function bounds(node) {
        const box = node.getBoundingClientRect();
        let left = Math.max(0, box.left), top = Math.max(0, box.top);
        let right = Math.min(innerWidth, box.right), bottom = Math.min(innerHeight, box.bottom);
        for (let p = node; p; p = p.parentElement) {
            const style = getComputedStyle(p);
            if (style.display === 'none' || style.visibility !== 'visible' ||
                style.contentVisibility === 'hidden' || Number(style.opacity) === 0) return null;
            if (p === node) continue;
            const clip = p.getBoundingClientRect();
            if (style.overflowX !== 'visible') {
                left = Math.max(left, clip.left);
                right = Math.min(right, clip.right);
            }
            if (style.overflowY !== 'visible') {
                top = Math.max(top, clip.top);
                bottom = Math.min(bottom, clip.bottom);
            }
        }
        return right > left && bottom > top ? {left, right, top, bottom} : null;
    }
    let visiblePlayers = 0;
    for (const player of players) {
        const frame = bounds(player);
        if (!frame || !foreground) continue;
        visiblePlayers++;
        const room = player.closest('.roomLive');
        const scope = room && room.querySelectorAll('.roomLiveVideo').length === 1 ? room : player;
        for (const banner of scope.querySelectorAll('.roomHalfTimeBanner')) {
            // Some layouts paint the ad as a sibling. Bind it only to a unique player in this room.
            const owner = banner.closest('.roomLiveVideo');
            if ((owner && owner !== player) || banner.closest('.roomLive') !== room) continue;
            const box = bounds(banner);
            if (!box) continue;
            const x = Math.max(box.left, frame.left), y = Math.max(box.top, frame.top);
            const width = Math.min(box.right, frame.right) - x;
            const height = Math.min(box.bottom, frame.bottom) - y;
            if (width <= 0 || height <= 0) continue;
            const atCenter = document.elementFromPoint(x + width / 2, y + height / 2);
            const atFront = !!atCenter && banner.contains(atCenter);
            // A small label or logo may have loaded while the center still shows AD LOADING.
            const images = [...banner.querySelectorAll('img')].filter(img => {
                if (!img.complete || !img.naturalWidth || !img.naturalHeight) return false;
                const area = bounds(img);
                return area && area.left < x + width && area.top < y + height &&
                       area.right > x && area.bottom > y;
            });
            const words = banner.innerText || '';
            banners.push({
                rect: {x, y, width, height},
                at_front: atFront,
                image_loaded: images.length > 0,
                center_image_loaded: images.includes(atCenter),
                loading_text_present: /\bad\s*loading\b/i.test(words),
                label_present: /half\s*time\s*ad\b/i.test(words),
                background_declared: getComputedStyle(banner).backgroundImage !== 'none'
            });
        }
    }
    return {foreground, visible_players: visiblePlayers, banners};
}"""
