"""Explicit dashboard product choices mapped onto the tracker's saved labels.
No availability, eligibility, or sportsbook enrollment is inferred."""
CATALOG = {
 "SPORTSBOOK": {
 "FanDuel Sportsbook":"FanDuel","Fanatics Sportsbook":"Fanatics","DraftKings Sportsbook":"DraftKings","Caesars Sportsbook":"Caesars","theScore Bet":"theScore Bet","Hard Rock Bet":"Hard Rock","BetMGM":"BetMGM","bet365":"bet365","BetRivers":"BetRivers","Bally Bet":"Bally Bet","ESPN BET (historical)":"ESPN BET"},
 "DFS_APP": {"PrizePicks":"PrizePicks","Underdog Picks":"Underdog","Sleeper Player Picks":"Sleeper","Betr Picks":"Betr","Chalkboard Social Sports Picks":"Chalkboard","Dabble (US)":"Dabble","DraftKings Pick6":"DK Pick6","Boom Sports (Boom Fantasy)":"Boom Sports","ParlayPlay":"ParlayPlay","Splash Sports QuickPicks":"Splash Sports QuickPicks","SmackTok":"Smacktok","Hotstreak (historical)":"Hotstreak"},
 "PREDICTION":{"Novig":"Novig","ProphetX":"ProphetX","Kalshi":"Kalshi","Polymarket (US)":"Polymarket","OG":"OG","FanDuel Predicts":"FD Predicts","DraftKings Predictions":"DK Predictions","Underdog Prediction Parlays":"Underdog Prediction Parlays"},
 "SOCIAL":{"Fliff":"Fliff","Onyx Odds":"Onyx","Thrillzz":"Thrillzz","Rebet":"Rebet","Courtside":"Courtside","Betr Social":"Betr Social"},
 "OFFSHORE":{"BetOnline":"BetOnline","Bovada":"Bovada","MyBookie":"MyBookie","BetWhale":"BetWhale","Bookmaker.eu":"BookMaker"},
}
LOOKUP={k.casefold():(v,typ) for typ,products in CATALOG.items() for k,v in products.items()}
for typ,products in CATALOG.items():
 for v in products.values():LOOKUP.setdefault(v.casefold(),(v,typ))
def dashboard_platform(value,rules):
 value=value.strip()
 if value.casefold() in LOOKUP:return LOOKUP[value.casefold()]
 return rules.canonical_platform(value)
