"""Per-run Test5 observations. Never persist frames, URLs, tokens or text."""

import asyncio


class DeliveryProbe:
    """Count the late marker on sockets created before and after confirmed logout."""

    def __init__(self):
        self.logged_out = False
        self.marker = None
        self.previous_hits = self.new_hits = 0
        self.previous = self.new = 0

    def bind(self, marker):
        if not self.logged_out or not marker.startswith("QA5-") or not marker.endswith("-after-exit"):
            raise ValueError("missing logout or test marker")
        self.marker = marker.encode()

    def attach(self, socket):
        previous = not self.logged_out
        if previous:
            self.previous += 1
        else:
            self.new += 1

        def received(data):
            if not self.marker or not isinstance(data, (str, bytes)):
                return
            if self.marker in (data.encode() if isinstance(data, str) else data):
                if previous:
                    self.previous_hits += 1
                else:
                    self.new_hits += 1

        socket.on("framereceived", received)

    def counts(self):
        return dict(
            before_logout=self.previous,
            after_logout=self.new,
            armed=self.marker is not None,
            prior_socket_hits=self.previous_hits,
            new_socket_hits=self.new_hits,
        )


async def sample_logout(lab, page, markers, read):
    """Keep the first observation even if foregrounding or later navigation fails."""
    from app.services.eval.care_matrix import assess

    now = asyncio.get_running_loop().time
    started = now()
    samples, times = [], []
    try:
        for index in range(4):
            if index == 1:
                await page.bring_to_front()
            if index:
                await asyncio.sleep(0.8)
            samples.append(await read(page, markers))
            times.append(round((now() - started) * 1000))
    except BaseException:
        reply = any(s["reply"] for s in samples)
        draft = any(s["draft"] for s in samples)
        if reply or draft:
            assess(
                lab,
                "RBA-08",
                dict(旧页签隔离=False if reply else None, 草稿隔离=False if draft else None),
                details=dict(
                    initial_exit=samples[0],
                    signed_out=samples[1:],
                    login_to_first_sample_ms=times[0],
                    sample_ms=times[1:],
                    visible_after_logout=reply,
                    switch_incomplete=True,
                ),
                reason="退出后旧页仍显示本轮测试内容，采样中断，按 P0 阻断",
            )
        raise
    return samples, times
