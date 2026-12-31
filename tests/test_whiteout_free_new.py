from cogs.tka_oracle import (_appointment_rows,_event_board_rows,_event_rows,
 _facility_filter,_state_no_troop_power,_transfer_rows,PLAYER_MENU_PAGES)

def test_event_helpers():
 data={"boards":[{"key":"overall","rows":[{"rank":1,"score":10,"current":{"nick_name":"Uno","alliance_abbr":"TKA"}}]}]}
 rows,meta=_event_board_rows(data);assert rows[0]["rank"]==1
 assert _event_rows({"events":[{"slug":"officer_project"}]})[0]["slug"]=="officer_project"
 assert "events" in [p[0] for p in PLAYER_MENU_PAGES]

def test_government_transfers_state_facilities():
 seats=_appointment_rows({"president":{"title":"President","player":{"nick_name":"Uno"}},"ministers":[{"title":"Vice","player":None}],"punishments":[]})
 assert [x[0] for x in seats]==["Presidente","Ministro"]
 assert _transfer_rows({"in":[{"nick_name":"Uno"}]},"in")[0]["nick_name"]=="Uno"
 assert _state_no_troop_power({"power":100,"troop_power":30})==70
 rows=[{"level":2,"state":"protected"},{"level":5,"is_vulnerable":True}]
 assert _facility_filter(rows,"vulnerables")[0]["level"]==5
 assert _facility_filter(rows,"nivel")[0]["level"]==5
