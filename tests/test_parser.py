from busstats.parser import decode_bus_html, parse_tablo_html

SAMPLE_HTML = """
<HTML><BODY>
<b>Табло автовокзала <u>ЛЬВІВ 2</b>, сутки: текущие</u>, по состоянию на:<span class="notranslate"> &nbsp;18.12.26 10:33 </span>
<table>
<tr BGCOLOR="#f2f9f9">
  <td class="notranslate"><b>10:35</b><br><font>18.12.26</font></td>
  <td><span class="notranslate pnw"><span class="pn" data-uk="ЛЬВІВ" data-l="LVIV">ЛЬВОВ</span> <span class="pnr">&#10216;2&#10217;</span></span>&nbsp;<br>&nbsp; - &nbsp;<a href="bus-order?b=460280&r=579%C0"><font><b>&nbsp;<span class="notranslate pnw"><span class="pn" data-uk="РАВА-РУСЬКА" data-l="RAVA-RUSKA">РАВА-РУССКАЯ</span># <span class="pnr">&#10216;ПІДЛ&#10217;</span></span></font></b></td></a>
  <td><b>12:55</b></td>
  <td><b>&nbsp;283.00</b> грн.</td>
  <td><b>(100%)&nbsp;<a href="tablo.pl?as=460280&d=0&r=579%C0">БОГДАН</a></b><br><font>&nbsp;АВТОСВІТ ТЗОВ</font></td>
  <td bgcolor="#9fff9f"><font><b><font size=-1>На платформе</font> 6 <br>(прибыл<span class="notranslate"> 10:16</span>)</b></font></td>
  <td><b><a href=tablo.pl?as=460280&d=0&r=579%C0>22</a><br></b></td>
</tr>
<tr BGCOLOR="#e2f9f9">
  <td><b>11:10</b><br><font>18.12.26</font></td>
  <td><span class="pn" data-uk="ЛЬВІВ">ЛЬВОВ</span> - <a href="bus-order?b=460280&r=2669"><font><b>&nbsp;ДІБРОВА#</font></b></td></a>
  <td><b>12:40</b></td>
  <td><b>&nbsp;200.00</b> грн.</td>
  <td><b>(95%)&nbsp;<a href="tablo.pl?as=460280&d=0&r=2669">ЕТАЛОН</a></b><br><font>&nbsp;ПЕРЕВІЗНИК</font></td>
  <td><b>Отбыл 11:18 18.12.26</b></td>
  <td><b>&nbsp;</b></td>
</tr>
<tr BGCOLOR="#f2f9f9">
  <td><b>11:25</b><br><font>18.12.26</font></td>
  <td><span class="pn" data-uk="ЛЬВІВ">ЛЬВОВ</span> - <a href="bus-order?b=460280&r=2285"><span class="pn" data-uk="ЗОЛОЧІВ">ЗОЛОЧЕВ</span></td></a>
  <td><b>13:00</b></td>
  <td><b>&nbsp;354.00</b> грн.</td>
  <td><b>(97%)&nbsp;<a href="tablo.pl?as=460280&d=0&r=2285">МЕРСЕДЕС</a></b><br><font>&nbsp;АТП</font></td>
  <td bgcolor="#ff0f0f"><b>Отменён</b></td>
  <td><b>&nbsp;</b></td>
</tr>
<tr BGCOLOR="#e2f9f9">
  <td><b>11:30</b><br><font>18.12.26</font></td>
  <td><span class="pn" data-uk="ЛЬВІВ">ЛЬВОВ</span> - <a href="bus-order?b=460280&r=1995"><span class="pn" data-uk="ЖОВКВА">ЖОЛКВА</span></td></a>
  <td><b>12:05</b></td>
  <td><b>&nbsp;94.00</b> грн.</td>
  <td><b>(0%)&nbsp;<a href="tablo.pl?as=460280&d=0&r=1995">ЕТАЛОН</a></b><br><font>&nbsp;АТП</font></td>
  <td bgcolor="#5fafaf"><b>Временно не курсирует</b></td>
  <td><b><a href=tablo.pl?as=460280&d=0&r=1995>22</a></b></td>
</tr>
</table>
</BODY></HTML>
"""


def test_parse_tablo_html_handles_all_variants() -> None:
    raw_bytes = SAMPLE_HTML.encode("windows-1251", errors="ignore")
    # Re-test directly on SAMPLE_HTML (note unicode 10216 entity works in HTML)
    board = parse_tablo_html(SAMPLE_HTML, station_id="460280", source="d0")
    assert board.board_timestamp == "2026-12-18 10:33"
    assert len(board.trips) == 4

    t0 = board.trips[0]
    assert t0.route_id == "579А"
    assert t0.dep_date == "2026-12-18"
    assert t0.dep_time == "10:35"
    assert t0.destination == "РАВА-РУСЬКА"
    assert t0.destination_ru == "РАВА-РУССКАЯ"
    assert t0.destination_note == "ПІДЛ"
    assert t0.price == 283.0
    assert t0.bus_model == "БОГДАН"
    assert t0.carrier == "АВТОСВІТ ТЗОВ"
    assert t0.regularity_pct == 100
    assert t0.status_code == "at_platform"
    assert t0.platform == "6"
    assert t0.arrived_platform_time == "10:16"
    assert t0.free_seats == 22

    # Missing data-uk fallback + departed delay
    t1 = board.trips[1]
    assert t1.route_id == "2669"
    assert t1.destination == "ДІБРОВА"
    assert t1.status_code == "departed"
    assert t1.actual_dep_time == "11:18"
    assert t1.delay_minutes == 8
    assert t1.free_seats is None

    # Cancelled
    t2 = board.trips[2]
    assert t2.status_code == "cancelled"
    assert t2.free_seats is None

    # Suspended
    t3 = board.trips[3]
    assert t3.status_code == "suspended"
    assert t3.free_seats == 22

    # Ensure windows-1251 decode doesn't crash
    decoded = decode_bus_html(raw_bytes)
    assert "Табло автовокзала" in decoded
