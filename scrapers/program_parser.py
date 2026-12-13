
import requests
from bs4 import BeautifulSoup

# 1. ANRF Programs page URL
url = "https://anrf.gov.in/programs/all-programs"

# 2. Download website HTML
try:
    response = requests.get(
        url,
        timeout=(10, 60),
        headers={
            "User-Agent": "Mozilla/5.0"
        }
    )

    response.raise_for_status()

except requests.exceptions.Timeout:
    print("Website took too long to respond.")
    raise SystemExit

except requests.exceptions.RequestException as error:
    print("Request failed:", error)
    raise SystemExit


# 3. Parse HTML
soup = BeautifulSoup(response.text, "html.parser")


# 4. Extract website title
print("=" * 60)
print("WEBSITE TITLE")
print("=" * 60)

if soup.title:
    print(soup.title.get_text(strip=True))
else:
    print("No title found.")


# 5. Extract page headings
print("\n" + "=" * 60)
print("PAGE HEADINGS")
print("=" * 60)

headings = soup.find_all(["h1", "h2", "h3", "h4"])

for heading in headings:
    text = heading.get_text(" ", strip=True)

    if text:
        print(heading.name, "->", text)


# 6. Extract all links
print("\n" + "=" * 60)
print("ALL PAGE LINKS")
print("=" * 60)

links = soup.find_all("a")

for link in links:
    text = link.get_text(" ", strip=True)
    href = link.get("href", "")

    if text and href:
        print(text, "->", href)


# 7. Extract potentially relevant funding links
print("\n" + "=" * 60)
print("POTENTIAL FUNDING LINKS")
print("=" * 60)

keywords = [
    "funding",
    "grant",
    "scheme",
    "proposal",
    "application",
    "program",
    "research",
    "opportunity",
    "fellowship",
    "innovation",
    "support"
]

for link in links:
    text = link.get_text(" ", strip=True)
    href = link.get("href", "")

    combined_text = (text + " " + href).lower()

    if any(word in combined_text for word in keywords):
        print(text, "->", href)


# 8. Extract readable page text
print("\n" + "=" * 60)
print("PAGE TEXT PREVIEW (FIRST 3000 CHARACTERS)")
print("=" * 60)

page_text = soup.get_text(separator=" ", strip=True)

print(page_text[:3000])


# 9. Display basic page statistics
print("\n" + "=" * 60)
print("PAGE STATISTICS")
print("=" * 60)

print("HTTP Status:", response.status_code)
print("Final URL:", response.url)
print("Total links:", len(links))
print("Total headings:", len(headings))
print("HTML characters:", len(response.text))

print("\n" + "=" * 60)
print("PROGRAM ELEMENT INSPECTION")
print("=" * 60)

target_words = [
    "Inclusive Growth",
    "Excellence in Science",
    "Capacity Building",
    "Industry-aligned Translational Research",
    "Global Positioning of India in Key Sectors"
]

for word in target_words:
    element = soup.find(
        string=lambda text: text and word.lower() in text.lower()
    )

    if element:
        print("\nFound:", word)
        print("HTML element:", element.parent.name)
        print("HTML structure:")
        print(element.parent.parent.prettify()[:1500])
    else:
        print("\nNot found:", word)

print("\n" + "=" * 60)
print("ANRF PROGRAM CATEGORIES")
print("=" * 60)

program_container = soup.find("div", id="programButton")

if program_container:
    program_buttons = program_container.find_all("button")

    for button in program_buttons:
        program_name = button.get_text(" ", strip=True)

        if program_name and program_name != "All Programs":
            print("Program:", program_name)

else:
    print("Program container not found.")
print("\n" + "=" * 60)
print("JAVASCRIPT FILES")
print("=" * 60)

scripts = soup.find_all("script", src=True)

for script in scripts:
    print(script.get("src"))
    print("\n" + "=" * 60)
print("PROGRAM JAVASCRIPT INSPECTION")
print("=" * 60)

js_url = "https://anrf.gov.in/assets/js/programs.js"

try:
    js_response = requests.get(
        js_url,
        timeout=(10, 30),
        headers={"User-Agent": "Mozilla/5.0"}
    )

    js_response.raise_for_status()

    js_code = js_response.text

    print("Status:", js_response.status_code)
    print("JavaScript length:", len(js_code))
    print("\nJavaScript preview:")
    print(js_code[:5000])

except requests.RequestException as error:
    print("JavaScript request failed:", error)