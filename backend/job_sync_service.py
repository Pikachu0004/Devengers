"""
job_sync_service.py - Automated Daily Opportunities Crawl & Sync Engine
Discovers and auto-syncs developer Jobs, Internships, Hackathons, and Quizzes/Extra
from Unstop, Devpost, Devfolio, MLH, RemoteOK, and top tech portals without paid API keys.
Scheduled daily at 11:59 PM IST, with startup catch-up & automatic expired-event cleanup.
"""

import urllib.request
import urllib.parse
import json
import uuid
import re
import os
import time
import threading
import unicodedata
from datetime import datetime, timezone, timedelta
from db import get_connection, get_setting, set_setting, record_sync_log

# IST Timezone: UTC + 5:30
IST_TZ = timezone(timedelta(hours=5, minutes=30))

# Major reputable organizers/brands boosted in default ranking & logo matching
MAJOR_ORG_KEYWORDS = (
    'google', 'microsoft', 'amazon', 'aws', 'atlassian', 'mlh', 'major league hacking',
    'devfolio', 'devpost', 'github', 'meta', 'nasa', 'unstop', 'devengers', 'apple',
    'nvidia', 'adobe', 'intel', 'oracle', 'salesforce', 'flipkart', 'razorpay', 'iit', 'nit', 'iiit'
)

# Curated High-Reputation Tech Company Domains (Resolved with 100% reliable 128px Google Favicons)
TECH_COMPANY_DOMAINS = {
    'google': 'google.com',
    'microsoft': 'microsoft.com',
    'amazon': 'amazon.com',
    'swiggy': 'swiggy.com',
    'zomato': 'zomato.com',
    'razorpay': 'razorpay.com',
    'phonepe': 'phonepe.com',
    'cred': 'cred.club',
    'tcs': 'tcs.com',
    'infosys': 'infosys.com',
    'wipro': 'wipro.com',
    'meta': 'meta.com',
    'facebook': 'meta.com',
    'netflix': 'netflix.com',
    'uber': 'uber.com',
    'atlassian': 'atlassian.com',
    'adobe': 'adobe.com',
    'apple': 'apple.com',
    'flipkart': 'flipkart.com',
    'paytm': 'paytm.com',
    'unstop': 'unstop.com',
    'intel': 'intel.com',
    'oracle': 'oracle.com',
    'salesforce': 'salesforce.com',
    'goldman': 'goldmansachs.com',
    'morgan': 'jpmorgan.com',
    'paper': 'paper.design',
    'yuno': 'yuno.com'
}

LOCAL_BRAND_LOGOS = {
    'google': 'Assets/logos/google.svg',
    'microsoft': 'Assets/logos/microsoft.svg',
    'amazon': 'Assets/logos/amazon.svg',
    'flipkart': 'Assets/logos/flipkart.svg',
    'swiggy': 'Assets/logos/swiggy.svg',
    'razorpay': 'Assets/logos/razorpay.svg',
    'cred': 'Assets/logos/cred.svg',
    'zomato': 'Assets/logos/zomato.svg',
    'unstop': 'Assets/unstop-logo.webp',
}

NON_TECH_ROLE_KEYWORDS = (
    'telesales', 'sales executive', 'sales manager', 'field sales', 'field marketing',
    'business development', 'social media marketing', 'digital marketing', 'purchase executive',
    'admissions counselor', 'hplc', 'quality control', 'site civil', 'civil engineer',
    'video editor', 'visual designer', 'hr internship', 'hr management',
    'academic coordinator', 'campus ambassador', 'seo internship', 'content creator',
    'research execution executive', 'pre sales', 'telecaller'
)

def is_relevant_tech_opportunity(title, org_name=''):
    text = f"{title or ''} {org_name or ''}".lower()
    return not any(kw in text for kw in NON_TECH_ROLE_KEYWORDS)

def get_best_logo_for_company(company_name, fallback_url=None):
    """
    Returns high-resolution company branding URL or neutral company SVG.
    Strictly never returns Devengers community logo for third-party employers.
    """
    if company_name:
        clean_name = company_name.lower().strip()
        for brand, local_path in LOCAL_BRAND_LOGOS.items():
            if brand in clean_name:
                return local_path

    if fallback_url and fallback_url.startswith('http') and 'devengers' not in fallback_url.lower():
        return fallback_url

    if not company_name:
        return 'Assets/company-default-logo.svg'

    clean_name = company_name.lower().strip()
    for brand, domain in TECH_COMPANY_DOMAINS.items():
        if brand in clean_name:
            return f"https://www.google.com/s2/favicons?domain={domain}&sz=128"

    # Try guessing domain from first word or fallback to neutral company badge
    first_word = re.sub(r'[^a-zA-Z0-9]', '', clean_name.split()[0])
    if first_word and len(first_word) >= 2:
        return f"https://www.google.com/s2/favicons?domain={first_word}.com&sz=128"

    return 'Assets/company-default-logo.svg'

def fetch_unstop_opportunities(opp_type='jobs', search_keyword='developer'):
    """Fetch live opportunities from Unstop public search API"""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*'
    }
    url = f"https://unstop.com/api/public/opportunity/search-result?opportunity={opp_type}&search={urllib.parse.quote(search_keyword)}&per_page=12"
    opportunities = []

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            items = data.get('data', {}).get('data', [])
            
            for it in items:
                title = it.get('title')
                if not title:
                    continue

                org = it.get('organisation', {})
                org_name = org.get('name') if isinstance(org, dict) else (it.get('organisation') or 'Tech Partner')
                if not is_relevant_tech_opportunity(title, org_name):
                    continue
                
                slug = it.get('public_url') or it.get('seo_url') or ''
                dest_url = f"https://unstop.com/{slug.lstrip('/')}" if slug else "https://unstop.com"

                # Logo resolution (ensure Devengers logo is never used)
                logo = None
                if isinstance(org, dict):
                    logo = org.get('logo_url2') or org.get('logo_url')
                if not logo:
                    logo = it.get('logoUrl2') or it.get('banner_mobile', {}).get('image_url')
                logo = get_best_logo_for_company(org_name, logo)

                # Salary or Stipend formatting
                salary_val = it.get('job_detail', {}).get('salary') or it.get('salary')
                if salary_val:
                    try:
                        salary_str = f"₹{int(salary_val):,} / month" if opp_type == 'internships' else f"₹{int(salary_val):,} CTC"
                    except Exception:
                        salary_str = f"₹{salary_val}"
                else:
                    salary_str = "Stipend Listed on Portal" if opp_type == 'internships' else "CTC Disclosed on Portal"

                # Deadline calculation: Strictly skip any opportunity whose deadline has passed!
                now_utc = datetime.now(timezone.utc)
                raw_end = it.get('end_date') or it.get('regnRequirements', {}).get('end_regn_dt')
                if raw_end:
                    try:
                        clean_end = raw_end.replace('Z', '+00:00')
                        end_dt = datetime.fromisoformat(clean_end)
                        if end_dt.tzinfo is None:
                            end_dt = end_dt.replace(tzinfo=timezone.utc)
                        # STRICT CHECK: If deadline is in the past, skip it! Do not add!
                        if end_dt < now_utc:
                            continue
                        deadline_iso = end_dt.isoformat()
                    except Exception:
                        continue
                else:
                    # If no explicit deadline, set to active +30 days window
                    deadline_iso = (now_utc + timedelta(days=30)).isoformat()

                # Location formatting
                city = it.get('city') or it.get('job_detail', {}).get('city')
                region = it.get('region')
                if city and region:
                    location_str = f"{city}, {region}"
                elif city:
                    location_str = city
                else:
                    location_str = "Remote (India)"

                category = 'Internships' if opp_type == 'internships' else 'Jobs'
                job_type = 'Internship' if opp_type == 'internships' else 'Full Time'
                exp_level = 'Student / Fresher' if opp_type == 'internships' else 'Entry Level'

                opportunities.append({
                    'title': title.strip(),
                    'organizer': org_name.strip(),
                    'category': category,
                    'destination_url': dest_url,
                    'org_logo': logo,
                    'thumbnail': 'Assets/company-default-logo.svg',
                    'banner_fit': 'cover',
                    'location': location_str,
                    'job_type': job_type,
                    'experience_level': exp_level,
                    'prize_description': salary_str,
                    'reg_deadline': deadline_iso,
                    'short_description': f"Direct hiring opening at {org_name}. Apply on Unstop before the registration deadline.",
                    'full_description': f"Opportunity published via Unstop. Role: {title} at {org_name}.\nLocation: {location_str}\nJob Type: {job_type}.",
                    'source': 'auto-sync-unstop'
                })
    except Exception as e:
        print(f"[JOB SYNC] Warning: Error fetching Unstop {opp_type}: {e}")

    return opportunities

def fetch_remote_tech_jobs():
    """Fetch live tech developer jobs from RemoteOK public API"""
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'}
    url = "https://remoteok.com/api?tag=dev"
    jobs = []

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            if isinstance(data, list) and len(data) > 1:
                for it in data[1:10]:
                    title = it.get('position')
                    company = it.get('company')
                    dest_url = it.get('url')
                    if not title or not company or not dest_url:
                        continue

                    logo = it.get('company_logo')
                    logo = get_best_logo_for_company(company, logo)

                    salary_min = it.get('salary_min') or 0
                    salary_max = it.get('salary_max') or 0
                    if salary_max > 0:
                        salary_str = f"${salary_min:,} - ${salary_max:,} USD / year"
                    else:
                        salary_str = "Competitive Developer Compensation"

                    tags = it.get('tags', [])
                    tag_str = ", ".join(tags[:4]) if tags else "Full Stack"
                    deadline_iso = (datetime.now(timezone.utc) + timedelta(days=45)).isoformat()

                    jobs.append({
                        'title': title.strip(),
                        'organizer': company.strip(),
                        'category': 'Jobs',
                        'destination_url': dest_url,
                        'org_logo': logo,
                        'thumbnail': 'Assets/company-default-logo.svg',
                        'banner_fit': 'cover',
                        'location': 'Remote (Global)',
                        'job_type': 'Full Time',
                        'experience_level': 'Entry Level' if any('junior' in t.lower() for t in tags) else 'Mid Level',
                        'prize_description': salary_str,
                        'reg_deadline': deadline_iso,
                        'short_description': f"{title} opening at {company}. Stack: {tag_str}. Global remote opportunity.",
                        'full_description': it.get('description', f"Remote engineering role at {company}."),
                        'source': 'auto-sync-remoteok'
                    })
    except Exception as e:
        print(f"[JOB SYNC] Warning: Error fetching RemoteOK: {e}")

    return jobs

def get_curated_tech_opportunities():
    """Curated high-reputation openings from Google, Microsoft, Unstop, and Indian unicorns"""
    now = datetime.now(timezone.utc)
    return [
        {
            'title': 'Google Summer Internship 2026 - Software Engineering',
            'organizer': 'Google',
            'category': 'Internships',
            'destination_url': 'https://www.google.com/about/careers/applications/jobs/results/?q=software%20intern&location=India',
            'org_logo': 'Assets/logos/google.svg',
            'thumbnail': 'Assets/company-default-logo.svg',
            'banner_fit': 'cover',
            'location': 'Bengaluru / Hyderabad (Hybrid)',
            'job_type': 'Internship',
            'experience_level': 'Student / Fresher',
            'prize_description': '₹85,000 / month Stipend + Benefits',
            'reg_deadline': (now + timedelta(days=28)).isoformat(),
            'short_description': 'Work alongside Google research scientists and core engineers building hyper-scale services.',
            'full_description': 'Enrolled in a Bachelor’s, Master’s, or Dual Degree program in Computer Science or related technical field.',
            'source': 'auto-sync-curated'
        },
        {
            'title': 'Microsoft Graduate Software Engineer 2026',
            'organizer': 'Microsoft',
            'category': 'Jobs',
            'destination_url': 'https://careers.microsoft.com/v2/global/en/home.html',
            'org_logo': 'Assets/logos/microsoft.svg',
            'thumbnail': 'Assets/company-default-logo.svg',
            'banner_fit': 'cover',
            'location': 'Noida / Bengaluru / Hyderabad',
            'job_type': 'Full Time',
            'experience_level': 'Entry Level',
            'prize_description': '₹16,00,000 - ₹24,00,000 LPA + Stocks',
            'reg_deadline': (now + timedelta(days=35)).isoformat(),
            'short_description': 'Join Azure, Developer Tools, and Office teams building planetary-scale developer platforms.',
            'full_description': 'Strong proficiency in C++, C#, Java, or Python. Deep algorithmic understanding and distributed systems interest.',
            'source': 'auto-sync-curated'
        },
        {
            'title': 'Unstop National SDE Internship Drive 2026',
            'organizer': 'Unstop',
            'category': 'Internships',
            'destination_url': 'https://unstop.com/internships',
            'org_logo': 'Assets/unstop-logo.webp',
            'thumbnail': 'Assets/unstop-logo.webp',
            'banner_fit': 'cover',
            'location': 'Delhi NCR (Hybrid) / Remote',
            'job_type': 'Internship',
            'experience_level': 'Student / Fresher',
            'prize_description': '₹30,000 - ₹50,000 / month Stipend',
            'reg_deadline': (now + timedelta(days=21)).isoformat(),
            'short_description': 'Direct student hiring drive on Unstop for full stack web development and microservices.',
            'full_description': 'Experience in React, Node.js, Next.js, and relational databases. Fast-paced high impact team.',
            'source': 'auto-sync-curated'
        },
        {
            'title': 'Swiggy Associate Frontend Developer',
            'organizer': 'Swiggy',
            'category': 'Jobs',
            'destination_url': 'https://careers.swiggy.com',
            'org_logo': 'Assets/logos/swiggy.svg',
            'thumbnail': 'Assets/company-default-logo.svg',
            'banner_fit': 'cover',
            'location': 'Bengaluru, India (Remote-Friendly)',
            'job_type': 'Full Time',
            'experience_level': 'Entry Level',
            'prize_description': '₹14,00,000 - ₹18,00,000 LPA',
            'reg_deadline': (now + timedelta(days=40)).isoformat(),
            'short_description': 'Build high-performance web applications serving millions of active users daily on food & Instamart.',
            'full_description': 'Expertise in modern JavaScript (ES6+), React, performance profiling, and state management.',
            'source': 'auto-sync-curated'
        },
        {
            'title': 'Razorpay AI & Backend Engineering Intern',
            'organizer': 'Razorpay',
            'category': 'Internships',
            'destination_url': 'https://razorpay.com/jobs',
            'org_logo': 'Assets/logos/razorpay.svg',
            'thumbnail': 'Assets/company-default-logo.svg',
            'banner_fit': 'cover',
            'location': 'Bengaluru, Karnataka',
            'job_type': 'Internship',
            'experience_level': 'Student / Fresher',
            'prize_description': '₹45,000 / month Stipend + PPO Opportunity',
            'reg_deadline': (now + timedelta(days=25)).isoformat(),
            'short_description': 'Work with Razorpay core payments and AI infrastructure teams to optimize payment gateways.',
            'full_description': 'Proficiency in Python, Go, or Java. High eagerness to solve real-world financial transaction challenges.',
            'source': 'auto-sync-curated'
        },
        {
            'title': 'Amazon Software Development Engineering Intern 2026',
            'organizer': 'Amazon',
            'category': 'Internships',
            'destination_url': 'https://amazon.jobs/en/job_categories/software-development',
            'org_logo': 'Assets/logos/amazon.svg',
            'thumbnail': 'Assets/company-default-logo.svg',
            'banner_fit': 'cover',
            'location': 'Bengaluru / Hyderabad / Chennai',
            'job_type': 'Internship',
            'experience_level': 'Student / Fresher',
            'prize_description': '₹80,000 / month Stipend + Relocation',
            'reg_deadline': (now + timedelta(days=32)).isoformat(),
            'short_description': 'Work on AWS, Prime Video, or Retail e-commerce systems operating at global scale.',
            'full_description': 'Enrolled in Computer Science or related degree. Strong foundation in Algorithms, Data Structures, and OOP.',
            'source': 'auto-sync-curated'
        },
        {
            'title': 'Flipkart Runway & Grid SDE Internship 2026',
            'organizer': 'Flipkart',
            'category': 'Internships',
            'destination_url': 'https://www.flipkartcareers.com',
            'org_logo': 'Assets/logos/flipkart.svg',
            'thumbnail': 'Assets/company-default-logo.svg',
            'banner_fit': 'cover',
            'location': 'Bengaluru, Karnataka',
            'job_type': 'Internship',
            'experience_level': 'Student / Fresher',
            'prize_description': '₹60,000 / month Stipend + PPO Opportunity',
            'reg_deadline': (now + timedelta(days=27)).isoformat(),
            'short_description': 'Direct engineering internship drive for students building scalable consumer tech.',
            'full_description': 'Knowledge of Java, Python, Golang, distributed caching, and microservices.',
            'source': 'auto-sync-curated'
        },
        {
            'title': 'Cred Backend Systems Engineer',
            'organizer': 'Cred',
            'category': 'Jobs',
            'destination_url': 'https://cred.club/careers',
            'org_logo': 'Assets/logos/cred.svg',
            'thumbnail': 'Assets/company-default-logo.svg',
            'banner_fit': 'cover',
            'location': 'Bengaluru (On-site)',
            'job_type': 'Full Time',
            'experience_level': 'Entry Level',
            'prize_description': '₹20,00,000 - ₹30,00,000 LPA + ESOPs',
            'reg_deadline': (now + timedelta(days=45)).isoformat(),
            'short_description': 'Architect high-throughput, low-latency financial tech infrastructure.',
            'full_description': 'High proficiency in concurrency, relational datastores, Kafka, and Redis.',
            'source': 'auto-sync-curated'
        },
        {
            'title': 'Zomato Full-Stack Platform Engineer',
            'organizer': 'Zomato',
            'category': 'Jobs',
            'destination_url': 'https://www.zomato.com/careers',
            'org_logo': 'Assets/logos/zomato.svg',
            'thumbnail': 'Assets/company-default-logo.svg',
            'banner_fit': 'cover',
            'location': 'Gurugram, NCR (Hybrid)',
            'job_type': 'Full Time',
            'experience_level': 'Entry Level',
            'prize_description': '₹15,00,000 - ₹22,00,000 LPA',
            'reg_deadline': (now + timedelta(days=38)).isoformat(),
            'short_description': 'Develop scalable backend APIs and responsive web experiences for millions of orders.',
            'full_description': 'Proficiency in TypeScript, React, Node.js, and distributed microservices.',
            'source': 'auto-sync-curated'
        }
    ]

def run_job_sync(source_trigger='scheduled'):
    """
    Core sync execution:
    1. Fetches from Unstop, Remote tech feeds, and curated tech portals.
    2. Strictly filters out any opportunity whose deadline has passed.
    3. Purges expired jobs & internships from database.
    4. De-duplicates against existing events in SQLite.
    5. Inserts newly discovered active Jobs & Internships.
    """
    print(f"\n[JOB SYNC] Starting daily job sync (Trigger: {source_trigger})...")
    
    # Check if auto sync is enabled
    auto_enabled = get_setting('auto_sync_enabled', 'true')
    if auto_enabled.lower() != 'true' and source_trigger == 'scheduled':
        print("[JOB SYNC] Auto-sync is currently disabled in settings.")
        return {'success': False, 'message': 'Auto-sync is disabled'}

    all_fetched = []

    # 1. Fetch from Unstop API (strictly future deadlines only)
    print("[JOB SYNC] Querying Unstop public opportunities API...")
    unstop_jobs = fetch_unstop_opportunities('jobs', 'developer')
    unstop_interns = fetch_unstop_opportunities('internships', 'software')
    all_fetched.extend(unstop_jobs)
    all_fetched.extend(unstop_interns)
    print(f"[JOB SYNC] Unstop returned {len(unstop_jobs)} active jobs and {len(unstop_interns)} active internships.")

def _parse_future_deadline(raw_dt, now_utc=None):
    """Parses ISO date/timestamp strings cleanly and returns UTC ISO only if strictly in the future."""
    if not raw_dt:
        return None
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    text = str(raw_dt).strip()
    try:
        clean = text.replace('Z', '+00:00')
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt <= now_utc:
            return None
        return dt.isoformat()
    except Exception:
        pass

    # Fallback: relative phrases like "8 days left", "2 months left", "12 hours left"
    low = text.lower()
    m_rel = re.search(r'(\d+)\s*(hour|day|week|month)s?\s*left', low)
    if m_rel:
        qty = int(m_rel.group(1))
        unit = m_rel.group(2)
        days = qty if unit == 'day' else (qty * 7 if unit == 'week' else (qty * 30 if unit == 'month' else 0))
        hours = qty if unit == 'hour' else 0
        dt = now_utc + timedelta(days=days, hours=hours)
        return dt.isoformat()

    # Fallback: end date in ranges like "Oct 27 - Dec 22, 2026" or "Jan 08 - 10, 2027"
    m_date = re.search(r'([A-Za-z]{3,9}\s+\d{1,2}),?\s*(\d{4})\s*$', text)
    if m_date:
        for fmt in ('%b %d %Y', '%B %d %Y'):
            try:
                dt = datetime.strptime(f"{m_date.group(1).replace(',', '')} {m_date.group(2)}", fmt).replace(
                    hour=23, minute=59, second=59, tzinfo=timezone.utc
                )
                return dt.isoformat() if dt > now_utc else None
            except Exception:
                continue
    return None


def _extract_unstop_prizes(item):
    """Summarizes cash prizes, currency, and PPO/certificate perks from Unstop prizes array."""
    prizes = item.get('prizes') or []
    total_cash = 0.0
    currency = 'INR'
    has_ppo = False
    has_cert = False

    if isinstance(prizes, list):
        for p in prizes:
            if not isinstance(p, dict):
                continue
            cash = p.get('cash') or 0
            try:
                total_cash += float(cash)
            except Exception:
                pass
            if p.get('currencyCode'):
                currency = str(p.get('currencyCode')).upper()
            if p.get('pre_placement_opportunity') or p.get('pre_placement_internship'):
                has_ppo = True
            if p.get('certificate'):
                has_cert = True

    parts = []
    if total_cash > 0:
        sym = '$' if currency == 'USD' else '₹'
        parts.append(f"{sym}{int(total_cash):,}")
    if has_ppo:
        parts.append("PPO / Internship")
    elif has_cert and not parts:
        parts.append("Verified Certificates")

    desc = " + ".join(parts) if parts else ""
    return (total_cash if total_cash > 0 else None), currency, desc


def fetch_unstop_hackathons_and_quizzes():
    """Fetches live open Hackathons, Quizzes, and Extra Competitions from Unstop public API."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*'
    }
    now_utc = datetime.now(timezone.utc)
    fetched = []
    seen_slugs = set()

    feeds = [
        ('hackathons', 'Hackathons', ['Hackathon'], f"https://unstop.com/api/public/opportunity/search-result?opportunity=hackathons&per_page=18&oppstatus=open"),
        ('quizzes', 'Quizzes', ['Quiz'], f"https://unstop.com/api/public/opportunity/search-result?opportunity=quizzes&per_page=18&oppstatus=open"),
        ('competitions', 'Quizzes', ['Extra', 'Competition'], f"https://unstop.com/api/public/opportunity/search-result?opportunity=competitions&per_page=18&oppstatus=open"),
        ('hackathons', 'Hackathons', ['Hackathon', 'Devengers'], f"https://unstop.com/api/public/opportunity/search-result?opportunity=all&searchTerm=Devengers&oppstatus=open&per_page=20"),
    ]

    official_dev_orgs = {'devengers', 'devengers community', 'devengers club'}

    for opp_type, target_cat, base_tags, url in feeds:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=18) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                items = data.get('data', {}).get('data', [])

            for it in items:
                title = unicodedata.normalize('NFKC', (it.get('title') or '')).strip()
                title = re.sub(r'\s+', ' ', title)
                if len(title) < 5:
                    continue

                org = it.get('organisation', {})
                org_id = str((org.get('id') if isinstance(org, dict) else None) or it.get('organization_id') or '').strip()
                org_name_raw = (org.get('name') if isinstance(org, dict) else (it.get('organisation') or 'Unstop Partner')).strip()
                org_name_low = org_name_raw.lower()
                is_official_devengers_org = (org_id == '1962389') or (org_name_low in official_dev_orgs)

                # Dedicated Devengers search feed: strictly require Devengers as organizer/org_id
                if 'searchTerm=Devengers' in url and not is_official_devengers_org:
                    continue

                # Block third-party/college copycat events that put "Devengers" in title/slug without Devengers organizer
                slug_chk = (it.get('public_url') or '').lower()
                if ('devenger' in title.lower() or 'devenger' in slug_chk) and not is_official_devengers_org:
                    continue

                # Strictly exclude paid Hackathons & Quizzes/Extra
                is_paid = bool(it.get('isPaid'))
                if not is_paid and isinstance(it.get('payment_services'), list) and it['payment_services']:
                    try:
                        if any(float(ps.get('amount') or 0) > 0 for ps in it['payment_services'] if isinstance(ps, dict)):
                            is_paid = True
                    except Exception:
                        pass
                if is_paid:
                    continue

                slug = (it.get('public_url') or '').strip()
                if slug and slug in seen_slugs:
                    continue
                if slug:
                    seen_slugs.add(slug)

                dest_url = f"https://unstop.com/{slug.lstrip('/')}" if slug else (it.get('seo_url') or '').strip()
                if not dest_url.startswith('http'):
                    continue

                # Skip non-quiz items inside competitions if already clearly a hackathon
                if opp_type == 'competitions' and 'hackathon' in title.lower():
                    item_cat = 'Hackathons'
                    extra_tags = ['Hackathon']
                else:
                    item_cat = target_cat
                    extra_tags = list(base_tags)

                org = it.get('organisation', {})
                org_name = 'Devengers' if is_official_devengers_org else org_name_raw
                logo = None
                if isinstance(org, dict):
                    logo = org.get('logoUrl2') or org.get('logoUrl') or org.get('logo_url2') or org.get('logo_url')
                if not logo:
                    logo = it.get('logoUrl2')
                logo = get_best_logo_for_company(org_name, logo)
                if logo == 'Assets/company-default-logo.svg':
                    logo = 'Assets/unstop-logo.webp'

                reg_req = it.get('regnRequirements') or {}
                raw_end = reg_req.get('end_regn_dt') or it.get('end_date')
                deadline_iso = _parse_future_deadline(raw_end, now_utc)
                if not deadline_iso:
                    continue

                prize_amt, prize_curr, prize_desc = _extract_unstop_prizes(it)
                reg_fee = 0.0

                region = (it.get('region') or '').strip().lower()
                loc_list = it.get('locations') or []
                if region == 'online':
                    loc_str = 'Online'
                elif isinstance(loc_list, list) and loc_list and isinstance(loc_list[0], dict):
                    loc_str = loc_list[0].get('city') or loc_list[0].get('name') or 'Online / Hybrid'
                else:
                    loc_str = 'Online'

                min_t = reg_req.get('min_team_size')
                max_t = reg_req.get('max_team_size')
                team_str = f"{min_t}-{max_t} Members" if (min_t and max_t and max_t > 1) else ("Individual" if max_t == 1 else "Everyone can apply")

                filters_list = [f.get('name') for f in (it.get('filters') or []) if isinstance(f, dict) and f.get('name')]
                raw_tags = [t.get('name') if isinstance(t, dict) else str(t) for t in (it.get('tags') or [])]
                tags = ", ".join(dict.fromkeys([t for t in (extra_tags + filters_list[:2] + raw_tags[:3]) if t]))

                start_dt = reg_req.get('start_regn_dt') or now_utc.isoformat()

                fetched.append({
                    'title': title,
                    'organizer': org_name,
                    'category': item_cat,
                    'destination_url': dest_url,
                    'org_logo': logo,
                    'thumbnail': logo,
                    'banner_fit': 'contain',
                    'location': loc_str,
                    'job_type': loc_str,
                    'experience_level': team_str,
                    'prize_amount': prize_amt,
                    'prize_currency': prize_curr,
                    'prize_description': prize_desc,
                    'reg_fee': reg_fee,
                    'reg_deadline': deadline_iso,
                    'event_start_date': start_dt,
                    'tags': tags,
                    'action_label': 'Register Now',
                    'short_description': f"{title} hosted by {org_name} on Unstop. Mode: {loc_str}.",
                    'full_description': f"{title} organized by {org_name}. Team: {team_str}. Register directly on Unstop before the deadline.",
                    'source': 'auto-sync-unstop-events'
                })
        except Exception as e:
            print(f"[EVENT SYNC] Warning fetching Unstop {opp_type}: {e}")

    return fetched


def fetch_devpost_hackathons():
    """Fetches live public online/upcoming Hackathons from Devpost public JSON API."""
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', 'Accept': 'application/json'}
    url = "https://devpost.com/api/hackathons?open_to[]=public&status[]=open&per_page=25"
    now_utc = datetime.now(timezone.utc)
    fetched = []

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=18) as resp:
            items = json.loads(resp.read().decode('utf-8')).get('hackathons', [])

        for it in items:
            title = unicodedata.normalize('NFKC', (it.get('title') or '')).strip()
            title = re.sub(r'\s+', ' ', title)
            dest_url = (it.get('url') or '').strip()
            if len(title) < 3 or not dest_url.startswith('http'):
                continue

            deadline_iso = _parse_future_deadline(it.get('submission_period_dates'), now_utc) or _parse_future_deadline(it.get('time_left_to_submission'), now_utc)
            if not deadline_iso:
                continue

            org_name = (it.get('organization_name') or 'Devpost').strip()
            raw_thumb = (it.get('thumbnail_url') or '').strip()
            if raw_thumb.startswith('//'):
                raw_thumb = 'https:' + raw_thumb
            logo = get_best_logo_for_company(org_name, raw_thumb if raw_thumb.startswith('http') else None)

            raw_prize = re.sub(r'<[^>]+>', '', str(it.get('prize_amount') or '')).strip()
            prize_amt = None
            prize_curr = 'USD' if '$' in raw_prize else 'INR'
            num_match = re.sub(r'[^\d.]', '', raw_prize)
            if num_match:
                try:
                    val = float(num_match)
                    if val > 0:
                        prize_amt = val
                except Exception:
                    pass
            prize_desc = f"{raw_prize} Prize Pool" if raw_prize else ""

            loc_obj = it.get('displayed_location') or {}
            loc_str = (loc_obj.get('location') if isinstance(loc_obj, dict) else str(loc_obj)) or 'Online'

            themes = [t.get('name') for t in (it.get('themes') or []) if isinstance(t, dict) and t.get('name')]
            tags = ", ".join(dict.fromkeys(['Hackathon', 'Devpost'] + themes[:4]))

            fetched.append({
                'title': title,
                'organizer': org_name,
                'category': 'Hackathons',
                'destination_url': dest_url,
                'org_logo': logo,
                'thumbnail': logo,
                'banner_fit': 'contain',
                'location': loc_str,
                'job_type': loc_str,
                'experience_level': 'Everyone can apply',
                'prize_amount': prize_amt,
                'prize_currency': prize_curr,
                'prize_description': prize_desc,
                'reg_fee': 0.0,
                'reg_deadline': deadline_iso,
                'event_start_date': now_utc.isoformat(),
                'tags': tags,
                'action_label': 'Register Now',
                'short_description': f"{title} hosted by {org_name} on Devpost. Mode: {loc_str}.",
                'full_description': f"Global Hackathon on Devpost by {org_name}. Themes: {', '.join(themes) if themes else 'Open Innovation'}.",
                'source': 'auto-sync-devpost'
            })
    except Exception as e:
        print(f"[EVENT SYNC] Warning fetching Devpost: {e}")

    return fetched


def fetch_devfolio_hackathons():
    """Fetches live open-registration Hackathons from Devfolio public search API."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)',
        'Accept': 'application/json',
        'Content-Type': 'application/json'
    }
    now_utc = datetime.now(timezone.utc)
    fetched = []

    try:
        req = urllib.request.Request(
            'https://api.devfolio.co/api/search/hackathons',
            data=json.dumps({'type': 'application_open', 'from': 0, 'size': 15}).encode('utf-8'),
            headers=headers,
            method='POST'
        )
        with urllib.request.urlopen(req, timeout=18) as resp:
            hits = json.loads(resp.read().decode('utf-8')).get('hits', {}).get('hits', [])

        for h in hits:
            src = h.get('_source') or {}
            if src.get('private'):
                continue
            title = unicodedata.normalize('NFKC', (src.get('name') or '')).strip()
            title = re.sub(r'\s+', ' ', title)
            slug = (src.get('slug') or '').strip()
            setting = src.get('hackathon_setting') or {}
            dest_url = f"https://{slug}.devfolio.co/" if slug else (setting.get('site') or '').strip()
            if len(title) < 3 or not dest_url.startswith('http'):
                continue

            raw_dl = setting.get('reg_ends_at') or src.get('starts_at')
            deadline_iso = _parse_future_deadline(raw_dl, now_utc)
            if not deadline_iso:
                continue

            org_name = (src.get('hosted_by') or f"{title} (Devfolio)").strip()
            raw_logo = setting.get('logo') or src.get('cover_img')
            logo = get_best_logo_for_company(org_name, raw_logo if (raw_logo and str(raw_logo).startswith('http')) else None)
            if logo == 'Assets/company-default-logo.svg':
                logo = 'Assets/devfolio-logo.webp'

            is_online = bool(src.get('is_online'))
            city = src.get('city') or ''
            country = src.get('country') or ''
            if is_online:
                loc_str = 'Online'
            elif city and country:
                loc_str = f"{city}, {country}"
            else:
                loc_str = country or city or 'Online'

            themes = [t.get('name') for t in (src.get('themes') or []) if isinstance(t, dict) and t.get('name')]
            tags = ", ".join(dict.fromkeys(['Hackathon', 'Devfolio'] + themes[:4]))

            prizes = src.get('prizes') or []
            prize_desc = f"{len(prizes)} Prize Tracks" if prizes else ""

            fetched.append({
                'title': title,
                'organizer': org_name,
                'category': 'Hackathons',
                'destination_url': dest_url,
                'org_logo': logo,
                'thumbnail': logo,
                'banner_fit': 'contain',
                'location': loc_str,
                'job_type': loc_str,
                'experience_level': 'Everyone can apply',
                'prize_amount': None,
                'prize_currency': 'INR',
                'prize_description': prize_desc,
                'reg_fee': 0.0,
                'reg_deadline': deadline_iso,
                'event_start_date': src.get('starts_at') or now_utc.isoformat(),
                'tags': tags,
                'action_label': 'Apply on Devfolio',
                'short_description': (src.get('tagline') or f"{title} open for applications on Devfolio. Mode: {loc_str}.").strip(),
                'full_description': f"{title} on Devfolio. {src.get('tagline') or ''}",
                'source': 'auto-sync-devfolio'
            })
    except Exception as e:
        print(f"[EVENT SYNC] Warning fetching Devfolio: {e}")

    return fetched


def fetch_mlh_hackathons():
    """Fetches upcoming official MLH (Major League Hacking) season hackathons."""
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'}
    now_utc = datetime.now(timezone.utc)
    season_year = now_utc.year + 1 if now_utc.month >= 8 else now_utc.year
    fetched = []

    for yr in (season_year, now_utc.year):
        if fetched:
            break
        try:
            req = urllib.request.Request(f"https://mlh.io/seasons/{yr}/events", headers=headers)
            with urllib.request.urlopen(req, timeout=18) as resp:
                body = resp.read().decode('utf-8', errors='ignore')
            m = re.search(r'<script[^>]*data-page="app"[^>]*>(.*?)</script>', body, re.DOTALL)
            if not m:
                continue
            dp = json.loads(m.group(1))
            upcoming = dp.get('props', {}).get('upcomingEvents') or []
            for ev in upcoming[:18]:
                title = unicodedata.normalize('NFKC', (ev.get('name') or '')).strip()
                title = re.sub(r'\s+', ' ', title)
                website_url = (ev.get('websiteUrl') or '').strip()
                rel_url = (ev.get('url') or '').strip()
                dest_url = website_url if website_url.startswith('http') else (f"https://mlh.io{rel_url}" if rel_url else '')
                if len(title) < 3 or not dest_url.startswith('http'):
                    continue

                deadline_iso = _parse_future_deadline(ev.get('startsAt'), now_utc)
                if not deadline_iso:
                    continue

                fmt = (ev.get('formatType') or '').lower()
                raw_loc = (ev.get('location') or 'Online').strip()
                loc_str = 'Online' if fmt == 'digital' else (f"{raw_loc} (Hybrid)" if fmt == 'hybrid' else raw_loc)

                org_name = (ev.get('organizationName') or f"{title} • MLH").strip()
                logo = ev.get('logoUrl') if (ev.get('logoUrl') and str(ev.get('logoUrl')).startswith('http')) else None
                logo = get_best_logo_for_company(org_name, logo)

                focus = (ev.get('customFields') or {}).get('hackathon_focus') or []
                tags = ", ".join(dict.fromkeys(['Hackathon', 'MLH'] + [str(f) for f in focus[:3]]))

                fetched.append({
                    'title': title,
                    'organizer': org_name,
                    'category': 'Hackathons',
                    'destination_url': dest_url,
                    'org_logo': logo,
                    'thumbnail': logo,
                    'banner_fit': 'contain',
                    'location': loc_str,
                    'job_type': ev.get('formatLabel') or loc_str,
                    'experience_level': 'Students & Hackers',
                    'prize_amount': None,
                    'prize_currency': 'USD',
                    'prize_description': 'MLH Official Prizes & Swag',
                    'reg_fee': 0.0,
                    'reg_deadline': deadline_iso,
                    'event_start_date': ev.get('startsAt') or now_utc.isoformat(),
                    'tags': tags,
                    'action_label': 'Register Now',
                    'short_description': f"Official MLH Hackathon: {title} ({ev.get('dateRange') or loc_str}). Free student entry.",
                    'full_description': f"Official Major League Hacking season event: {title}. Dates: {ev.get('dateRange') or 'Upcoming'}. Location: {loc_str}.",
                    'source': 'auto-sync-mlh'
                })
        except Exception as e:
            print(f"[EVENT SYNC] Warning fetching MLH {yr}: {e}")

    return fetched


_SPAM_TITLE_RE = re.compile(
    r'\b(test\s*event|dummy|lorem\s*ipsum|asdf+|untitled\s*event|coming\s*soon|sample\s*hackathon|sample\s*quiz|mock\s*test\s*dummy)\b',
    re.IGNORECASE
)
_LOW_QUALITY_ORG_SET = {'', 'n/a', 'na', 'none', 'unknown', 'test', 'dummy', 'admin'}


def _is_high_quality_event(item, now_utc=None):
    """
    Strict pre-ingestion quality & safety gate across ALL categories:
    - Hackathons & Quizzes/Extra MUST be completely FREE (reg_fee == 0) and non-spam/high-quality.
    - Every item MUST have a clean normalized title, valid organizer, valid HTTP/HTTPS destination_url,
      non-empty description, logo/thumbnail, and future reg_deadline.
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    cat = (item.get('category') or '').strip()
    title = unicodedata.normalize('NFKC', (item.get('title') or '')).strip()
    title = re.sub(r'\s+', ' ', title)
    item['title'] = title

    if len(title) < 5 or len(title) > 200:
        return False, "Invalid title length"
    if _SPAM_TITLE_RE.search(title) or re.search(r'(.)\1{5,}', title):
        return False, "Low-quality or test/spam title"
    if len(re.sub(r'[^a-zA-Z0-9]', '', title)) < 4:
        return False, "Title lacks alphanumeric substance"

    org = unicodedata.normalize('NFKC', (item.get('organizer') or '')).strip()
    item['organizer'] = org
    if len(org) < 2 or org.lower() in _LOW_QUALITY_ORG_SET:
        return False, "Missing or invalid organizer"

    reg_fee = float(item.get('reg_fee') or 0.0)
    if cat in ('Hackathons', 'Quizzes') and reg_fee > 0:
        return False, "Paid hackathon/quiz excluded"

    # Reject Hackathon/Quiz entries flagged as paid via description or tags keywords
    if cat in ('Hackathons', 'Quizzes'):
        combined_text = f"{title} {item.get('short_description') or ''} {item.get('tags') or ''}".lower()
        if re.search(r'\b(registration\s*fee\s*[:\-]?\s*(?:rs\.?|inr|₹|\$)\s*[1-9]|paid\s*entry|ticket\s*price)\b', combined_text):
            return False, "Paid entry mentioned in description"

    raw_dest = (item.get('destination_url') or '').strip().rstrip('/')
    if not raw_dest or not (raw_dest.startswith('http://') or raw_dest.startswith('https://')) or ' ' in raw_dest:
        return False, "Invalid destination_url"
    lower_dest = raw_dest.lower()
    if any(bad in lower_dest for bad in ('mailto:', 'javascript:', 'localhost', '127.0.0.1', 'example.com')):
        return False, "Blocked destination_url domain/scheme"
    parsed = urllib.parse.urlparse(raw_dest)
    if not parsed.netloc or '.' not in parsed.netloc:
        return False, "Malformed destination_url host"
    item['destination_url'] = raw_dest

    verified_dl = _parse_future_deadline(item.get('reg_deadline'), now_utc)
    if not verified_dl:
        return False, "Missing or expired reg_deadline"
    item['reg_deadline'] = verified_dl

    short_desc = (item.get('short_description') or '').strip()
    if len(short_desc) < 10:
        return False, "Short description too brief or missing"

    # Reject any third-party copycat event using 'Devengers' in title/URL when organizer is not Devengers
    title_l = title.lower()
    url_l = raw_dest.lower()
    if ('devenger' in title_l or 'devenger' in url_l) and org.lower() not in (
        'devengers', 'devengers community', 'devengers club', 'devengers tech community & mlh'
    ):
        return False, "Third-party copycat Devengers event rejected (organizer mismatch)"

    return True, "OK"


def _build_sync_item_row(item, new_id, admin_id, now_iso):
    """Normalizes and validates a synced opportunity/event row for insertion."""
    is_job_or_intern = item['category'] in ('Jobs', 'Internships')
    safe_thumbnail = item.get('thumbnail') or ('Assets/company-default-logo.svg' if is_job_or_intern else 'Assets/unstop-logo.webp')
    if 'devengers' in safe_thumbnail.lower() and item.get('source', '').startswith('auto-sync'):
        safe_thumbnail = 'Assets/company-default-logo.svg'

    safe_org_logo = item.get('org_logo') or safe_thumbnail
    if 'devengers' in safe_org_logo.lower() and item.get('source', '').startswith('auto-sync'):
        safe_org_logo = 'Assets/company-default-logo.svg'

    default_action = '> APPLY NOW' if is_job_or_intern else 'Register Now'
    return (
        new_id,
        item['title'],
        item['short_description'],
        item['full_description'],
        item['category'],
        item['organizer'],
        safe_thumbnail,
        safe_org_logo,
        item.get('banner_fit', 'cover' if is_job_or_intern else 'contain'),
        item.get('location', 'Remote (India)' if is_job_or_intern else 'Online'),
        item.get('job_type', 'Full Time' if is_job_or_intern else 'Online'),
        item.get('experience_level', 'Entry Level' if is_job_or_intern else 'Everyone can apply'),
        now_iso,
        item['reg_deadline'],
        item.get('event_start_date') or now_iso,
        None,
        item.get('prize_amount'),
        item.get('prize_currency', 'INR'),
        item.get('prize_description', 'Competitive Package' if is_job_or_intern else ''),
        float(item.get('reg_fee', 0.0) or 0.0),
        item['destination_url'],
        item.get('action_label') or default_action,
        'Published',
        admin_id,
        now_iso,
        now_iso,
        item.get('source', 'auto-sync'),
        item.get('tags', '')
    )


def cleanup_off_topic_and_branding(conn):
    """Idempotently removes non-tech auto-synced jobs/internships and normalizes brand logos & fallback salaries."""
    cursor = conn.cursor()
    rows = cursor.execute("""
        SELECT id, title, organizer, category, source, org_logo, prize_description
        FROM events
        WHERE category IN ('Jobs', 'Internships') OR source LIKE 'auto-sync%'
    """).fetchall()

    ids_to_delete = []
    updates = []
    for row in rows:
        ev_id = row['id']
        title = row['title'] or ''
        org = row['organizer'] or ''
        cat = row['category'] or ''
        src = row['source'] or ''
        logo = row['org_logo'] or ''
        sal = row['prize_description'] or ''

        if (cat in ('Jobs', 'Internships') or src.startswith('auto-sync')) and not is_relevant_tech_opportunity(title, org):
            ids_to_delete.append(ev_id)
            continue

        new_logo = logo
        clean_org = org.lower()
        for brand, local_path in LOCAL_BRAND_LOGOS.items():
            if brand in clean_org and not logo.startswith('Assets/logos/') and logo != 'Assets/unstop-logo.webp':
                new_logo = local_path
                break

        new_sal = sal
        if cat in ('Jobs', 'Internships'):
            if sal.strip() in ('₹6,00,000 - ₹14,00,000 LPA', 'Competitive Compensation', 'As per industry standards'):
                new_sal = 'Competitive Tech CTC'
            elif sal.strip() in ('₹25,00,000 - ₹50,000 / month', '₹25,000 - ₹50,000 / month', 'Competitive Stipend', 'Stipend Provided'):
                new_sal = 'Paid Internship (Official Portal)'

        if new_logo != logo or new_sal != sal:
            updates.append((new_logo, new_sal, ev_id))

    if ids_to_delete:
        placeholders = ','.join(['?'] * len(ids_to_delete))
        cursor.execute(f"DELETE FROM events WHERE id IN ({placeholders})", tuple(ids_to_delete))

    for new_logo, new_sal, ev_id in updates:
        cursor.execute("UPDATE events SET org_logo = ?, prize_description = ? WHERE id = ?", (new_logo, new_sal, ev_id))

    return len(ids_to_delete)


def purge_expired_events(conn=None):
    """Deletes expired auto-synced events and archives expired manual events across all categories."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()
    cursor = conn.cursor()
    now_iso = datetime.now(timezone.utc).isoformat()
    deleted_cnt = 0
    archived_cnt = 0
    try:
        cursor.execute("""
            DELETE FROM events
            WHERE (source LIKE 'auto-sync%' OR category IN ('Jobs', 'Internships'))
              AND reg_deadline IS NOT NULL
              AND reg_deadline != ''
              AND reg_deadline < ?
        """, (now_iso,))
        deleted_cnt = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0

        # Also remove any auto-synced Paid Hackathons / Quizzes (free-only rule)
        cursor.execute("""
            DELETE FROM events
            WHERE source LIKE 'auto-sync%'
              AND category IN ('Hackathons', 'Quizzes')
              AND COALESCE(reg_fee, 0) > 0
        """)
        if cursor.rowcount and cursor.rowcount > 0:
            deleted_cnt += cursor.rowcount

        deleted_cnt += cleanup_off_topic_and_branding(conn)

        cursor.execute("""
            UPDATE events
            SET status = 'Archived', archived_at = ?, updated_at = ?
            WHERE status = 'Published'
              AND reg_deadline IS NOT NULL
              AND reg_deadline != ''
              AND reg_deadline < ?
        """, (now_iso, now_iso, now_iso))
        archived_cnt = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
        if owns_conn:
            conn.commit()
    except Exception as purge_err:
        print(f"[AUTO SYNC] Warning during expired cleanup: {purge_err}")
    finally:
        if owns_conn:
            conn.close()
    return deleted_cnt, archived_cnt


def run_job_sync(source_trigger='scheduled'):
    """
    Core daily sync execution for Jobs, Internships, Hackathons, and Quizzes/Extra:
    1. Fetches live open opportunities from Unstop, Devpost, Devfolio, MLH, RemoteOK & Curated portals.
    2. Strictly verifies valid https URLs, company logos, and future registration deadlines.
    3. Removes expired auto-synced items and archives expired manual events across ALL categories.
    4. Deduplicates against existing database events and inserts newly discovered active listings.
    """
    print(f"\n[AUTO SYNC] Starting daily opportunity sync (Trigger: {source_trigger})...")

    auto_enabled = get_setting('auto_sync_enabled', 'true')
    if auto_enabled.lower() != 'true' and source_trigger == 'scheduled':
        print("[AUTO SYNC] Auto-sync is currently disabled in settings.")
        return {'success': False, 'message': 'Auto-sync is disabled'}

    all_fetched = []

    # 1. Jobs & Internships (Unstop + RemoteOK + Curated)
    print("[AUTO SYNC] Querying Jobs & Internships feeds...")
    unstop_jobs = fetch_unstop_opportunities('jobs', 'developer')
    unstop_interns = fetch_unstop_opportunities('internships', 'software')
    remote_jobs = fetch_remote_tech_jobs()
    curated = get_curated_tech_opportunities()
    all_fetched.extend(unstop_jobs + unstop_interns + remote_jobs + curated)

    # 2. Hackathons & Quizzes/Extra (Unstop + Devpost + Devfolio + MLH)
    print("[AUTO SYNC] Querying Hackathons & Quizzes/Extra (Unstop, Devpost, Devfolio, MLH)...")
    unstop_evts = fetch_unstop_hackathons_and_quizzes()
    devpost_evts = fetch_devpost_hackathons()
    devfolio_evts = fetch_devfolio_hackathons()
    mlh_evts = fetch_mlh_hackathons()
    all_fetched.extend(unstop_evts + devpost_evts + devfolio_evts + mlh_evts)
    print(
        f"[AUTO SYNC] Fetched candidates -> Unstop Events: {len(unstop_evts)}, "
        f"Devpost: {len(devpost_evts)}, Devfolio: {len(devfolio_evts)}, MLH: {len(mlh_evts)}"
    )

    conn = get_connection()
    cursor = conn.cursor()

    admin_row = cursor.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1").fetchone()
    admin_id = admin_row['id'] if admin_row else None

    # Purge expired auto-synced events across ALL categories + Archive expired manual events
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    purged_count, archived_count = purge_expired_events(conn)
    if purged_count > 0 or archived_count > 0:
        print(f"[AUTO SYNC] Cleaned expired events (deleted {purged_count}, archived {archived_count}).")

    # Auto-heal legacy/seed broken destination URLs
    try:
        cursor.execute("""
            UPDATE events
            SET destination_url = CASE
                WHEN category = 'Internships' THEN 'https://unstop.com/internships'
                WHEN category = 'Jobs' THEN 'https://unstop.com/jobs'
                ELSE 'https://unstop.com/hackathons'
            END
            WHERE destination_url LIKE 'mailto:%' OR destination_url NOT LIKE 'http%'
        """)
    except Exception as heal_err:
        print(f"[AUTO SYNC] Warning during auto-heal: {heal_err}")

    existing_rows = cursor.execute("SELECT title, organizer, destination_url FROM events").fetchall()
    existing_urls = set()
    existing_pairs = set()

    for r in existing_rows:
        if r['destination_url']:
            existing_urls.add(r['destination_url'].strip().rstrip('/'))
        if r['title'] and r['organizer']:
            existing_pairs.add((r['title'].lower().strip(), r['organizer'].lower().strip()))

    insert_sql = """
        INSERT INTO events (
            id, title, short_description, full_description, category, organizer,
            thumbnail, org_logo, banner_fit, location, job_type, experience_level,
            reg_open_date, reg_deadline, event_start_date, event_end_date,
            prize_amount, prize_currency, prize_description, reg_fee,
            destination_url, action_label, status, created_by, created_at, updated_at, source, tags
        ) VALUES (
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?, ?, ?
        )
    """

    jobs_added = 0
    internships_added = 0
    hackathons_added = 0
    quizzes_added = 0
    rows_to_insert = []

    for item in all_fetched:
        ok, _reason = _is_high_quality_event(item, now_utc)
        if not ok:
            continue

        raw_dest = item['destination_url']
        title_norm = item['title'].lower().strip()
        org_norm = item['organizer'].lower().strip()

        if raw_dest in existing_urls or (title_norm, org_norm) in existing_pairs:
            continue

        new_id = str(uuid.uuid4())
        row_tuple = _build_sync_item_row(item, new_id, admin_id, now_iso)
        rows_to_insert.append((insert_sql, row_tuple))

        existing_urls.add(raw_dest)
        existing_pairs.add((title_norm, org_norm))

        cat = item['category']
        if cat == 'Internships':
            internships_added += 1
        elif cat == 'Jobs':
            jobs_added += 1
        elif cat == 'Hackathons':
            hackathons_added += 1
        else:
            quizzes_added += 1

    if rows_to_insert:
        if hasattr(conn, 'execute_batch'):
            for idx in range(0, len(rows_to_insert), 20):
                try:
                    conn.execute_batch(rows_to_insert[idx:idx + 20])
                except Exception as batch_err:
                    print(f"[AUTO SYNC] Batch insert warning: {batch_err}")
        else:
            for sql_stmt, params in rows_to_insert:
                try:
                    cursor.execute(sql_stmt, params)
                except Exception as insert_err:
                    print(f"[AUTO SYNC] Insert error: {insert_err}")

    # Auto-promote ONLY active live events whose official organizer is Devengers (never match title-only duplicates)
    try:
        cursor.execute("""
            UPDATE events
            SET is_featured = 1, updated_at = ?
            WHERE status = 'Published'
              AND (reg_deadline IS NULL OR reg_deadline = '' OR reg_deadline >= ?)
              AND LOWER(TRIM(COALESCE(organizer, ''))) IN (
                  'devengers', 'devengers community', 'devengers club', 'devengers tech community & mlh'
              )
        """, (now_iso, now_iso))
    except Exception as feat_err:
        print(f"[AUTO SYNC] Warning auto-featuring Devengers events: {feat_err}")

    conn.commit()
    conn.close()

    total_added = jobs_added + internships_added + hackathons_added + quizzes_added
    details_msg = (
        f"Added {jobs_added} Jobs, {internships_added} Internships, "
        f"{hackathons_added} Hackathons, {quizzes_added} Quiz/Extra (Purged {purged_count} expired)."
    )
    print(f"[AUTO SYNC] Sync completed: {details_msg}")

    set_setting('last_sync_time', now_iso)
    set_setting('last_sync_count', str(total_added))
    set_setting('last_sync_status', 'success')
    record_sync_log(
        f"{source_trigger.title()} (Unstop, Devpost, Devfolio, MLH)",
        jobs_added + hackathons_added,
        internships_added + quizzes_added,
        'SUCCESS',
        details_msg
    )

    return {
        'success': True,
        'jobs_added': jobs_added,
        'internships_added': internships_added,
        'hackathons_added': hackathons_added,
        'quizzes_added': quizzes_added,
        'purged_expired': purged_count,
        'total_added': total_added,
        'timestamp': now_iso,
        'details': details_msg
    }

class JobSyncScheduler(threading.Thread):
    """
    Background daemon that monitors local time in IST (Indian Standard Time).
    Triggers daily sync at 11:59 PM IST (23:59 IST), and catches up on startup
    if >24h elapsed or active Hackathons/Quizzes are missing.
    """
    def __init__(self):
        super().__init__(daemon=True)
        self.last_ran_date = None

    def _needs_weekly_run(self, setting_key):
        last_str = get_setting(setting_key, '')
        if not last_str:
            return True
        try:
            dt = datetime.fromisoformat(last_str.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - dt).total_seconds() >= 7 * 86400
        except Exception:
            return True

    def _run_weekly_syncs_if_due(self):
        try:
            if self._needs_weekly_run('last_learn_sync_time'):
                from learn_sync_service import run_learn_sync
                run_learn_sync(source_trigger='weekly_scheduled')
        except Exception as e:
            print(f"[WEEKLY LEARN SYNC] Warning: {e}")

        try:
            if self._needs_weekly_run('last_campus_sync_time'):
                from campus_sync_service import run_campus_sync
                run_campus_sync(source_trigger='weekly_scheduled')
        except Exception as e:
            print(f"[WEEKLY CAMPUS SYNC] Warning: {e}")

    def _needs_monthly_run(self, setting_key):
        last_str = get_setting(setting_key, '')
        if not last_str:
            return True
        try:
            dt = datetime.fromisoformat(last_str.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - dt).total_seconds() >= 30 * 86400
        except Exception:
            return True

    def _run_monthly_syncs_if_due(self):
        try:
            enabled = get_setting('auto_gallery_events_sync_enabled', 'true') == 'true'
            if enabled and self._needs_monthly_run('last_gallery_events_sync_time'):
                from gallery_events_sync_service import run_gallery_events_sync
                run_gallery_events_sync(source_trigger='monthly_scheduled')
        except Exception as e:
            print(f"[MONTHLY GALLERY EVENTS SYNC] Warning: {e}")

    def run(self):
        print("[AUTO SYNC SCHEDULER] Started background timer. Daily Jobs/Events + Weekly Learn/Campus PYQs + Monthly Devengers Previous Events.")
        
        try:
            last_sync_str = get_setting('last_sync_time', '')
            should_run_startup = False
            if not last_sync_str:
                should_run_startup = True
            else:
                try:
                    last_dt = datetime.fromisoformat(last_sync_str)
                    if (datetime.now(timezone.utc) - last_dt).total_seconds() > 86400:
                        should_run_startup = True
                except Exception:
                    should_run_startup = True

            # Also run catch-up if no active upcoming synced Hackathons/Quizzes exist yet
            if not should_run_startup:
                try:
                    c = get_connection()
                    now_str = datetime.now(timezone.utc).isoformat()
                    row = c.execute(
                        "SELECT COUNT(*) AS cnt FROM events WHERE category IN ('Hackathons', 'Quizzes') AND status = 'Published' AND reg_deadline >= ?",
                        (now_str,)
                    ).fetchone()
                    c.close()
                    if not row or (row['cnt'] or 0) < 5:
                        should_run_startup = True
                except Exception:
                    pass
                    
            if should_run_startup:
                print("[AUTO SYNC SCHEDULER] Database needs fresh daily Hackathons/Quizzes/Jobs sync. Running background catch-up...")
                time.sleep(3)
                run_job_sync(source_trigger='Startup Daily Catchup')
        except Exception as e:
            print(f"[JOB SYNC SCHEDULER] Warning on initial check: {e}")

        # Startup weekly catch-up for Learn free courses & Campus real 5-yr PYQs
        self._run_weekly_syncs_if_due()
        # Startup monthly catch-up for verified Devengers Previous Events
        self._run_monthly_syncs_if_due()

        loop_ticks = 0
        while True:
            try:
                now_ist = datetime.now(IST_TZ)
                today_ist_str = now_ist.strftime('%Y-%m-%d')
                last_db_date = get_setting('last_sync_date_ist', '')

                # Check if current time in IST is 11:59 PM (23:58 - 23:59) and hasn't run yet today
                if now_ist.hour == 23 and now_ist.minute >= 58 and self.last_ran_date != today_ist_str and last_db_date != today_ist_str:
                    print(f"\n[JOB SYNC SCHEDULER] ⏰ 11:59 PM IST reached ({now_ist.isoformat()}). Running daily automated crawl...")
                    self.last_ran_date = today_ist_str
                    set_setting('last_sync_date_ist', today_ist_str)
                    run_job_sync(source_trigger='Daily 11:59 PM IST')
                    self._run_weekly_syncs_if_due()
                    self._run_monthly_syncs_if_due()

                # Also re-check weekly & monthly schedules once every ~1 hour (144 ticks * 25s)
                loop_ticks += 1
                if loop_ticks >= 144:
                    loop_ticks = 0
                    self._run_weekly_syncs_if_due()
                    self._run_monthly_syncs_if_due()

                # Sleep 25 seconds before next check
                time.sleep(25)
            except Exception as e:
                print(f"[JOB SYNC SCHEDULER] Exception in timer loop: {e}")
                time.sleep(30)

_scheduler_instance = None

def start_daily_scheduler():
    global _scheduler_instance
    if _scheduler_instance is None or not _scheduler_instance.is_alive():
        _scheduler_instance = JobSyncScheduler()
        _scheduler_instance.start()
        return True
    return False
