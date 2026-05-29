"""Unit tests for media modules — no Chrome needed."""
import pytest
from agent_browser.media_dash import _parse_iso_duration, _parse_mpd


class TestIsoDuration:
    def test_minutes_seconds(self):
        assert _parse_iso_duration("PT5M30S") == 330.0

    def test_hours_minutes(self):
        assert _parse_iso_duration("PT1H30M") == 5400.0

    def test_days(self):
        assert _parse_iso_duration("P1DT2H") == 93600.0

    def test_seconds_only(self):
        assert _parse_iso_duration("PT45S") == 45.0

    def test_fractional_seconds(self):
        assert _parse_iso_duration("PT1.5S") == 1.5

    def test_empty(self):
        assert _parse_iso_duration("") == 0.0

    def test_invalid(self):
        assert _parse_iso_duration("not a duration") == 0.0

    def test_full_format(self):
        assert _parse_iso_duration("P2DT3H4M5S") == 2 * 86400 + 3 * 3600 + 4 * 60 + 5


class TestParseMpd:
    def test_segment_template_with_duration(self):
        mpd = '''<MPD mediaPresentationDuration="PT10M">
          <Period><AdaptationSet mimeType="video/mp4">
            <Representation id="1" bandwidth="5000000">
              <SegmentTemplate media="seg_$Number$.m4s" initialization="init.mp4"
                               startNumber="1" timescale="1000" duration="4000"/>
            </Representation>
          </AdaptationSet></Period>
        </MPD>'''
        segments = _parse_mpd(mpd, "https://cdn.example.com/", None)
        assert len(segments) == 151  # 1 init + 150 data (600s / 4s)

    def test_segment_timeline(self):
        mpd = '''<MPD>
          <Period><AdaptationSet mimeType="video/mp4">
            <Representation id="1" bandwidth="3000000">
              <SegmentTemplate media="seg_$Number$.m4s" initialization="init.mp4" startNumber="0" timescale="90000">
                <SegmentTimeline>
                  <S d="180000" r="4"/>
                </SegmentTimeline>
              </SegmentTemplate>
            </Representation>
          </AdaptationSet></Period>
        </MPD>'''
        segments = _parse_mpd(mpd, "https://cdn.example.com/", None)
        assert len(segments) == 6  # 1 init + 5 data (r=4 means 5 repeats)

    def test_segment_list(self):
        mpd = '''<MPD>
          <Period><AdaptationSet mimeType="video/mp4">
            <Representation id="1" bandwidth="2000000">
              <SegmentList>
                <Initialization sourceURL="init.mp4"/>
                <SegmentURL media="seg1.m4s"/>
                <SegmentURL media="seg2.m4s"/>
                <SegmentURL media="seg3.m4s"/>
              </SegmentList>
            </Representation>
          </AdaptationSet></Period>
        </MPD>'''
        segments = _parse_mpd(mpd, "https://cdn.example.com/", None)
        assert len(segments) == 4  # 1 init + 3 data

    def test_quality_selection(self):
        mpd = '''<MPD mediaPresentationDuration="PT1M">
          <Period><AdaptationSet mimeType="video/mp4">
            <Representation id="low" bandwidth="1000000" height="480">
              <SegmentTemplate media="low_$Number$.m4s" initialization="init_low.mp4"
                               startNumber="1" timescale="1000" duration="4000"/>
            </Representation>
            <Representation id="high" bandwidth="5000000" height="1080">
              <SegmentTemplate media="high_$Number$.m4s" initialization="init_high.mp4"
                               startNumber="1" timescale="1000" duration="4000"/>
            </Representation>
          </AdaptationSet></Period>
        </MPD>'''
        segments = _parse_mpd(mpd, "https://cdn.example.com/", "1080p")
        assert "high_" in segments[1]

    def test_no_duration_fallback(self):
        mpd = '''<MPD>
          <Period><AdaptationSet mimeType="video/mp4">
            <Representation id="1" bandwidth="5000000">
              <SegmentTemplate media="seg_$Number$.m4s" initialization="init.mp4"
                               startNumber="1" timescale="1000" duration="4000"/>
            </Representation>
          </AdaptationSet></Period>
        </MPD>'''
        segments = _parse_mpd(mpd, "https://cdn.example.com/", None)
        # Falls back to 7200s (2h) when no mediaPresentationDuration
        assert len(segments) == 1801  # 1 init + 1800 data
