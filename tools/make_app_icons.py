"""Original monogram icon tiles (no brand logos) for the seed-apps command. Run: python3 tools/make_app_icons.py"""
import colorsys, os, re
from PIL import Image, ImageDraw, ImageFont, ImageFilter
APPS = [  # (group, name, emoji, accent)
 ("Streaming","Netflix","🎬","#e50914"),("Streaming","Prime Video","📺","#00a8e1"),("Streaming","Disney+ Hotstar","✨","#1f3a93"),
 ("Streaming","SonyLIV","🎞","#6a1b9a"),("Streaming","ZEE5","📡","#7b2cbf"),("Streaming","YouTube Premium","▶","#ff0000"),
 ("Streaming","JioCinema","🎥","#c2185b"),("Streaming","Crunchyroll","🍥","#f47521"),("Streaming","Apple TV+","🍏","#3a3a3c"),
 ("Streaming","HBO Max","🎭","#5b2bd6"),("Streaming","Hulu","🟢","#1ce783"),("Streaming","Sun NXT","☀","#f9a825"),
 ("Streaming","Discovery+","🌍","#1769ff"),("Streaming","Lionsgate Play","🦁","#d81b60"),("Streaming","MX Player","⏯","#2979ff"),("Streaming","Aha","🎬","#ff6f00"),
 ("Music","Spotify","🎧","#1db954"),("Music","Apple Music","🎵","#fa243c"),("Music","YouTube Music","🎶","#ff0033"),
 ("Music","JioSaavn","🎼","#2bc5b4"),("Music","Gaana","🎤","#e72c30"),("Music","Amazon Music","🎙","#25d1da"),("Music","Tidal","🌊","#1c1c1e"),("Music","Deezer","🎚","#a238ff"),
 ("AI Tools","ChatGPT","🤖","#10a37f"),("AI Tools","Gemini","💠","#4285f4"),("AI Tools","Claude","🧠","#d97757"),("AI Tools","Perplexity","🔎","#1fb8cd"),
 ("AI Tools","Midjourney","🎨","#3b3b98"),("AI Tools","Microsoft Copilot","🛰","#0078d4"),("AI Tools","Grok","⚡","#2b2b2b"),
 ("Design & Work","Canva","🖌","#00c4cc"),("Design & Work","Adobe","🅰","#fa0f00"),("Design & Work","CapCut","✂","#1b1b1f"),
 ("Design & Work","Microsoft 365","📎","#d83b01"),("Design & Work","Notion","📝","#37352f"),("Design & Work","Grammarly","✍","#15c39a"),
 ("Design & Work","LinkedIn Premium","💼","#0a66c2"),("Learning","Duolingo","🦉","#58cc02"),("Learning","Coursera","🎓","#0056d2"),("Learning","Skillshare","📚","#00ff84"),
 ("VPN","NordVPN","🛡","#4687ff"),("VPN","ExpressVPN","🔐","#da3940"),("VPN","Surfshark","🦈","#1ea2b1"),("VPN","ProtonVPN","🔒","#6d4aff"),
 ("Gaming","Xbox Game Pass","🎮","#107c10"),("Gaming","PlayStation Plus","🕹","#0070d1"),("Gaming","Steam","♨","#1b2838"),("Gaming","Discord Nitro","💬","#5865f2"),
 ("Social","Telegram Premium","✈","#27a7e7"),("Social","Snapchat+","👻","#fffc00"),("Social","Tinder","🔥","#fd5564"),("Social","Bumble","🐝","#ffc629"),
]
def slug(n): return re.sub(r"[^a-z0-9]+","-",n.lower()).strip("-")
def mono(n):
    w=[x for x in re.split(r"[\s&+]+",n) if x]
    return (w[0][0]+w[1][0]).upper() if len(w)>1 and len(w[0])>1 else n[:1].upper()
def shade(h,f):
    r,g,b=[int(h[i:i+2],16)/255 for i in (1,3,5)]; hh,l,s=colorsys.rgb_to_hls(r,g,b); l=max(0,min(1,l*f))
    r,g,b=colorsys.hls_to_rgb(hh,l,s); return tuple(int(x*255) for x in (r,g,b))
def lum(h): r,g,b=[int(h[i:i+2],16) for i in (1,3,5)]; return (.299*r+.587*g+.114*b)/255
S=512
def tile(name,acc):
    base=Image.new("RGBA",(S,S),(0,0,0,0)); top,bot=shade(acc,1.22),shade(acc,.62)
    g=Image.new("RGBA",(S,S))
    for y in range(S):
        t=y/S; g.paste(tuple(int(top[i]*(1-t)+bot[i]*t) for i in range(3))+(255,),(0,y,S,y+1))
    m=Image.new("L",(S,S),0); ImageDraw.Draw(m).rounded_rectangle((0,0,S-1,S-1),radius=112,fill=255)
    base.paste(g,(0,0),m)
    d=ImageDraw.Draw(base,"RGBA")
    # soft glossy highlight + inner rim
    gl=Image.new("RGBA",(S,S),(0,0,0,0)); ImageDraw.Draw(gl).ellipse((-90,-300,S+90,215),fill=(255,255,255,46))
    base=Image.alpha_composite(base,Image.composite(gl,Image.new("RGBA",(S,S),(0,0,0,0)),m))
    d=ImageDraw.Draw(base,"RGBA"); d.rounded_rectangle((3,3,S-4,S-4),radius=110,outline=(255,255,255,70),width=3)
    txt=mono(name); dark=lum(acc)>.62
    f=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",210 if len(txt)==1 else 170)
    bb=d.textbbox((0,0),txt,font=f); tw,th=bb[2]-bb[0],bb[3]-bb[1]; x,y=(S-tw)/2-bb[0],(S-th)/2-bb[1]-52
    sh=Image.new("RGBA",(S,S),(0,0,0,0)); ImageDraw.Draw(sh).text((x,y+10),txt,font=f,fill=(0,0,0,120)); sh=sh.filter(ImageFilter.GaussianBlur(10))
    base=Image.alpha_composite(base,sh); d=ImageDraw.Draw(base)
    ink=(20,20,28,255) if dark else (255,255,255,255)
    d.text((x,y),txt,font=f,fill=ink)
    fs=64
    while fs>26:
        fn=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",fs); nb=d.textbbox((0,0),name,font=fn)
        if nb[2]-nb[0]<=S-90: break
        fs-=3
    d.text(((S-(nb[2]-nb[0]))/2-nb[0],S-120),name,font=fn,fill=ink[:3]+(235,))
    return base.resize((256,256),Image.LANCZOS)
if __name__=="__main__":
    out=os.path.join(os.path.dirname(__file__),"..","web","assets","apps"); os.makedirs(out,exist_ok=True)
    for grp,n,e,a in APPS: tile(n,a).save(os.path.join(out,slug(n)+".png"),optimize=True)
    print(len(APPS),"icons")
