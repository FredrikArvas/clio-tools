Stake=env["property.stakeholder"]
def find(suffix, name, status):
    return Stake.search([("property_id.code","=like","% "+suffix),("partner_id.name","ilike",name),("partner_status","=",status)])
UPD=[ # (fastighet, namn, status, fält-dict)
 ("2:98","Setterqvist","former_owner",{"date_to":"2019-11-21","date_to_precision":"exact","source":"manual","source_ref":"Mail 2019-11-20 (Setterqvist till info@): byter ägare 2019-11-21"}),
 ("2:98","Kenneth Svensson","legal_owner",{"date_from":"2019-11-21","date_from_precision":"exact","source":"manual","source_ref":"Mail 2019-11-20"}),
 ("2:144","Theill","former_owner",{"date_to":"2023-03-10","date_to_precision":"exact","source":"manual","source_ref":"Mail 2023-03-03 (tillträde 10 mars). OBS överlåtelser.xlsx anger 2023-10-04/2023-11-01"}),
 ("2:144","Davill","legal_owner",{"date_from":"2023-03-10","date_from_precision":"exact","source":"manual","source_ref":"Mail 2023-03-03 (tillträde 10 mars)"}),
 ("2:144","Glas","legal_owner",{"date_from":"2023-03-10","date_from_precision":"exact","source":"manual","source_ref":"Mail 2023-03-03 (tillträde 10 mars)"}),
 ("2:175","Södergren","former_owner",{"date_to":"2023-11-01","date_to_precision":"exact","source":"overlatelse","source_ref":"överlåtelser.xlsx: överlåtelse 2023-10-04, tillträde 2023-11-01"}),
 ("2:175","Randel","legal_owner",{"date_from":"2023-11-01","date_from_precision":"exact","source":"overlatelse","source_ref":"överlåtelser.xlsx: tillträde 2023-11-01"}),
 ("2:233","Svensson","former_owner",{"date_to":"2023-11-01","date_to_precision":"exact","source":"overlatelse","source_ref":"överlåtelser.xlsx: överlåtelse 2023-10-04, tillträde 2023-11-01"}),
 ("2:233","ttström","legal_owner",{"date_from":"2023-11-01","date_from_precision":"exact","source":"overlatelse","source_ref":"överlåtelser.xlsx: tillträde 2023-11-01"}),
 ("2:228","Sundin","former_owner",{"date_to":"2023-07-27","date_to_precision":"approx","source":"manual","source_ref":"Mail 2023-07-27 (nya ägare 'precis köpt'). OBS överlåtelser.xlsx anger 2023-10-04/2023-11-01"}),
 ("2:228","Kromm","legal_owner",{"date_from":"2023-07-27","date_from_precision":"approx","source":"manual","source_ref":"Mail 2023-07-27"}),
 ("2:224","Kerstin Pettersson","former_owner",{"date_to":"2020-09-08","date_to_precision":"approx","source":"manual","source_ref":"Mail 2020-09-08 (ägarbyte anmält)"}),
 ("2:224","Melinder","legal_owner",{"date_from":"2020-09-08","date_from_precision":"approx","source":"manual","source_ref":"Mail 2020-09-08"}),
]
for suf,name,status,vals in UPD:
    recs=find(suf,name,status)
    for r in recs:
        v=dict(vals)
        if "date_to" in v and r.date_from and r.date_from>fields_to_date(v["date_to"]) if False else False: pass
        r.write(v)
    print("RES",suf,name,status,len(recs))
env.cr.commit(); print("RES COMMIT")
