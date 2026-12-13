
import requests
from bs4 import BeautifulSoup

url = "https://anrf.gov.in/"

try:
    response = requests.get(url, timeout=(10, 60))
    response.raise_for_status()

except requests.exceptions.Timeout:
    print("Website took too long to respond.")
    exit()

except requests.exceptions.RequestException as error:
    print("Request failed:", error)
    exit()

soup = BeautifulSoup(response.text, "html.parser")

print("Website Title:")
print(soup.title.text.strip())


print("\nPotential Funding Links:")

keywords = [
    "funding",
    "grant",
    "scheme",
    "call for proposal",
    "application",
    "program",
    "proposal",
    "research",
    "opportunity",
    "fellowship",
    "innovation",
    "support"
]

links = soup.find_all("a")

for link in links:
    text = link.get_text(strip=True)
    href = link.get("href", "")

    if any(word in text.lower() for word in keywords):
        print(text, "->", href)
