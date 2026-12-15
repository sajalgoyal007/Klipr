"""Ten coherent Hindi beats for the full-length local render acceptance probe."""
from __future__ import annotations


def scenes() -> list[dict]:
    beats = [
        ("पुराने कागज़ से मीरा ने एक अनोखी कहानी बनाई।", "नई कहानी", "daylight", "magnifier", "thinking", "think"),
        ("सब बोले, इन टुकड़ों में आखिर क्या खास है?", "एक सवाल", "room", "spotlight", "shocked", "hands_up"),
        ("उसने पहले हर किरदार की छोटी तस्वीर काटी।", "पहला कदम", "room", "calendar", "happy", "point"),
        ("फिर हाथों में जोड़ लगाए, किरदार हिलने लगा।", "हिलते हाथ", "lab", "magnifier", "thinking", "wave"),
        ("सिर्फ तस्वीर थी पहले, अब पूरी कहानी बोलती थी।", "फर्क देखिए", "newsroom", "comparison", "shocked", "hands_up"),
        ("शेर की दहाड़ सुनकर छोटा खरगोश चौंक गया।", "कहानी का मोड़", "daylight", "spotlight", "shocked", "hands_up"),
        ("अँधेरे मंच पर रोशनी पड़ी, डर भी बदल गया।", "रोशनी का खेल", "night", "spotlight", "sad", "idle"),
        ("मीरा ने आवाज़ मिलाई, और सब ध्यान से देखने लगे।", "आवाज़ का जादू", "room", "clock", "happy", "point"),
        ("जो हँस रहे थे, उन्होंने भी खूब तालियाँ बजाईं।", "मेहनत की जीत", "daylight", "trophy", "happy", "wave"),
        ("कागज़ पुराना था, पर सोच ने उसे नया बनाया।", "नई सोच", "daylight", "trophy", "happy", "wave"),
    ]
    result=[]
    for i,(text,badge,stage,prop,emotion,gesture) in enumerate(beats):
        cast = [{"id":"meera", "kind":"hero", "role":"hero"}]
        speaker="hero"
        if i==1:
            cast.append({"id":"boss", "kind":"boss", "role":"villain"})
            speaker="villain"
        if i==5:
            cast=[{"id":"lion","kind":"lion","role":"villain"}, {"id":"rabbit","kind":"rabbit","role":"hero"}]
            speaker="villain"
        result.append({"text":text,"caption":text,"badge":badge,"stage":stage,"prop":prop,
                       "emotion":emotion,"gesture":gesture,"cast":cast,"speaker":speaker,
                       "sfx":("paper_whoosh","pop","ding","suspense")[i%4],
                       "camera_motion":("float_drift","push_in","pan_left","pan_right","pull_back")[i%5],
                       "mood_light":"mystic_moonlight" if stage=="night" else "victory_sunburst" if i>7 else "golden_morning"})
    return result
