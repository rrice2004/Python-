# Python Logfile Search

LogSearch is a Python-based command-line log and artifact search utility designed to support Security Operations Center (SOC) operations, digital forensics, incident response (DFIR), and threat hunting. The utility enables analysts to efficiently identify Indicators of Compromise (IOCs), including keywords, IP addresses, CIDR ranges, and MAC addresses, across large collections of security logs and host-based artifacts. With enhanced search capabilities, multithreaded processing, nested ZIP archive inspection, optional fuzzy matching, and structured JSONL reporting, LogSearch streamlines evidence collection and analysis. Built with configurable resource limits and defensive file processing, the tool helps reduce manual review time, accelerate incident triage, and identify relevant evidence during security investigations.

Supported File Formats
The script currently supports searching across the following evidence and log formats commonly encountered during investigations:

* .ini - Configuration files
* .log - Application, system, and security logs
* .txt - Plain text files
* .csv - Comma-separated data files
* .json - JSON-formatted data and logs
* .xml - XML-formatted data and logs
* .xlsx - Microsoft Excel spreadsheets
* .docx - Microsoft Word documents
* .zip - ZIP archives, including nested ZIP archives containing supported text-based files


<br />
<br />

## Installation

```
Built and tested with Python 3.12.7

See requirements.txt for required modules and pinned versions.

```

## Usage example


```sh
usage: testing.py [-h] -D DIRECTORY [-K KEYWORDS] [-I IPS] [-M MACS] [-P] [--fuzzy] [--fuzzy-threshold FUZZY_THRESHOLD] [--files | --matches] [--include PATTERN]
                  [--exclude PATTERN] [--workers WORKERS] [--max-file-mib MAX_FILE_MIB] [--max-expanded-mib MAX_EXPANDED_MIB] [--zip-depth ZIP_DEPTH] [--case CASE_ID]
                  [--jsonl] [--quiet] [--verbose] [--show-skipped]

Fast, defensive multi-file IOC search utility.

Default behavior:
  * Exact keyword, IP, CIDR, and MAC matching
  * XML/JSON/INI/CSV/log files are searched as raw text
  * ZIP archives are searched without extraction
  * Nested ZIP depth defaults to 2
  * Fuzzy keyword matching is opt-in

Example:
  LogSearch.py -D C:\Logs -I 192.168.1.25,10.0.0.0/24 -K Cisco,Netgear

options:
  -h, --help            show this help message and exit
  -D DIRECTORY, --directory DIRECTORY
  -K KEYWORDS, --keywords KEYWORDS
                        Comma-separated literal keywords
  -I IPS, --ip IPS      Comma-separated IPs or CIDRs
  -M MACS, --mac MACS   Comma-separated MAC addresses
  -P, --prefix          Enable validated IP/MAC prefixes
  --fuzzy               Enable approximate keyword matching
  --fuzzy-threshold FUZZY_THRESHOLD
  --files               One result per file/member and term (default)
  --matches             Show all locations and previews
  --include PATTERN     Only search matching top-level paths; repeatable, e.g. --include "*.zip"
  --exclude PATTERN     Skip matching top-level paths; repeatable, e.g. --exclude "*debug*"
  --workers WORKERS     Concurrent files (default: 1)
  --max-file-mib MAX_FILE_MIB
                        Maximum top-level file/archive member size (default: 100)
  --max-expanded-mib MAX_EXPANDED_MIB
                        Maximum expanded content per archive (default: 500)
  --zip-depth ZIP_DEPTH
                        Maximum nested ZIP depth (default: 2)
  --case CASE_ID        Case ID included in JSONL
  --jsonl               Output JSON Lines for automation instead of normal text
  --quiet
  --verbose             Show file/member failures
  --show-skipped        Show unsupported top-level extension counts

```

# Single Keyword Search
```sh  
python LogFileSearch.py -D c:\temp -K payload

Found 1 file(s) containing the keyword 'payload':
c:\temp\New Text Document.txt

 ```

# Multiple Keyword Search
```sh
python LogFileSearch.py -D c:\temp -K payload,.net

Found 1 file(s) containing the keyword 'payload':
c:\temp\New Text Document.txt
Found 1 file(s) containing the keyword '.net':
c:\temp\UninstalItems.log
```
> Keywords containing spaces must be passed as a single quoted argument:
> -K "file server,login failure"

<br />
<br />

# Single IP Search
```sh
python LogFileSearch.py -D C:\temp -I 10.0.0.1

Found 1 file(s) containing the keyword 'IP-10.0.0.1':
c:\temp\New Text Document.txt
```
<br />
<br />

# CIDR IP Search
```sh
python LogFileSearch.py -D C:\temp -I 192.168.1.0/24

[FOUND] IP-192.168.1.0/24 -> C:\temp\UninstallItems.log
[FOUND] IP-192.168.1.0/24 -> C:\temp\New Text Document.txt

```
<br />
<br />

# Prefix IP Search (Opt‑In)
```sh
python LogFileSearch.py -D C:\temp -P -I 192.168.1.

[FOUND] IP-192.168.1. -> C:\temp\New Text Document.txt
```
<br />
<br />

# Single Mac Address Search
```sh
python LogFileSearch.py -D c:\temp -M "AA:BB:CC:11:22:33"

Found 2 file(s) containing the keyword 'MAC-AA:BB:CC:11:22:33':
c:\temp\rips\export.ini
c:\temp\rips\export.log
```
<br />
<br />

# Prefix MAC Address Search (Opt‑In)
```sh
python LogFileSearch.py -D C:\temp -P -M AA:BB:CC

[FOUND] MAC-AA:BB:CC -> C:\temp\rips\export.ini
```
> Mac addresses can be entered in any of the following formats: AA:BB:CC:11:22:33, AABBCC112233, AA-BB-CC-11-22-33

<br />
<br />

# Combined Search Example
```sh
python LogFileSearch.py \
  -D C:\temp \
  -K "adobe,file server" \
  -I 192.168.1.1,10.0.0.0/8 \
  -M AA:BB:CC:11:22:33 

[FOUND] adobe                 -> C:\temp\UninstallItems.log
[FOUND] file server           -> C:\temp\New Text Document.txt
[FOUND] IP-192.168.1.1        -> C:\temp\New Text Document.txt
[FOUND] IP-10.0.0.0/8         -> C:\temp\rips\export.ini
[FOUND] MAC-AA:BB:CC:11:22:33 -> C:\temp\rips\export.log

```


<br />
<br />
<br />

## Release History

### v1.0.0 -

Major overhaul of LogSearch with improved search accuracy, performance, security, and reporting capabilities.

### Added
- **Archive Searching**
  - ZIP and nested ZIP support.
  - Search archives without extracting files.
  - Configurable archive depth and size limits.
- **Performance**
  - Multithreaded file processing.
  - Configurable worker count.
- **Search Enhancements**
  - File inclusion and exclusion filters.
  - Detailed match locations and previews.
  - DOCX table searching.
- **Reporting**
  - JSONL output for automation.
  - Investigation case tracking.
  - Processing statistics and error reporting.

### Changed
- Replaced FuzzyWuzzy with RapidFuzz.
- Made fuzzy matching optional instead of automatic.
- Improved IP, CIDR, and MAC address validation.
- Changed JSON, XML, and INI searching to raw text.
- Redesigned search engine for improved maintainability.

### Security Improvements
- Added ZIP bomb protection and compression limits.
- Added file size and resource consumption limits.
- Added symbolic-link and archive path protections.
- Improved error handling and failure reporting.
- Reduced false positives in MAC address matching.

### Compatibility Notes
- Fuzzy matching now requires `--fuzzy`.
- Default fuzzy threshold increased from 75 to 90.
- Some search results may differ from v0.1.0.






## v0.1.0

### Changed
- Complete rewrite, added the following fixes and upgrades:
  - Quote safe argument sanitization for keywords, IPs, and MACs
  - Explicit Windows vs Linux quoting guidance in --help output
  - Support for CIDR notation in IP searches (e.g. 10.0.0.0/8, 192.168.1.0/24)
  - Optional prefix matching for IP addresses (-P / --prefix)
  - Optional prefix matching for MAC addresses (-P / --prefix)
  - Separate prefix matching functions for IPs and MACs
  - Explicit opt-in prefix mode (default behavior unchanged)
  - Improved IP regex extraction from mixed content
  - Validation and warning for invalid IP or CIDR input
  - Colored terminal output (auto disabled with --quiet)
  - --quiet flag for minimal / script friendly output
  - --case flag for incident or case identifier tagging
  - Improved argparse help formatting (RawTextHelpFormatter)
  - Consistent processing across subdirectories
  - Dedicated processing handlers for TXT, CSV, XLSX, DOCX, INI, JSON, XML
  - Unified result structure by file type (text / json / xml)
  - Fuzzy keyword matching with adjustable threshold
  - Explicit separation of strict matching vs prefix matching logic

---

## v0.0.6

### Fixed
- Fixed issues with OS Walk and openpyxl.

---

## v0.0.5

### Added
- Added .xml and .json file search function.

---

## v0.0.4

### Added
- Added .ini file search function.

### Changed
- Rewrote the argparse so that it functions correctly with switches.

### Fixed
- Fixed the IP and MAC search function to take use input correctly.

---

## v0.0.3

### Added
- Added fuzzywuzzy function to help with potential partial matches.

### Fixed
- Fixed output to where in some instances it was outputting the same file for each instance of a keyword to just listing the single file, regardless of how many times the keyword was found.

---

## v0.0.2

### Added
- Added ArgeParse function

### Fixed
- Validated if keyword is not found, it's listed in the output.

---

## v0.0.1

### Initial Release
- Initial Release.





   
<br />
<br />
<br />
