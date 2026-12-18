import os
import io
import re
import csv
import time
import glob
import shlex
import zipfile
import yagmail
import requests
import subprocess
import platform
from pathlib import Path

from cache import *
from status import *
from config import *
from utils import (
    DEFAULT_MAX_ARCHIVE_BYTES,
    DEFAULT_MAX_HTTP_BYTES,
    safe_extract_zip,
    safe_http_get,
    validate_http_url,
)

# Default timeout (seconds) for outbound HTTP calls so a slow or unresponsive
# host cannot hang the outreach run indefinitely.
HTTP_TIMEOUT = 30


class Outreach:
    """
    Class that houses the methods to reach out to businesses.
    """

    def __init__(self) -> None:
        """
        Constructor for the Outreach class.

        Returns:
            None
        """
        # Check if go is installed
        self.go_installed = os.system("go version") == 0

        # Set niche
        self.niche = get_google_maps_scraper_niche()

        # Set email credentials
        self.email_creds = get_email_credentials()

    def _find_scraper_dir(self) -> str:
        candidates = sorted(glob.glob("google-maps-scraper-*"))
        for candidate in candidates:
            if os.path.isdir(candidate) and os.path.exists(
                os.path.join(candidate, "go.mod")
            ):
                return candidate
        return ""

    def is_go_installed(self) -> bool:
        """
        Check if go is installed.

        Returns:
            bool: True if go is installed, False otherwise.
        """
        # Check if go is installed
        try:
            subprocess.call(["go", "version"])
            return True
        except Exception as e:
            return False

    def unzip_file(self, zip_link: str) -> None:
        """
        Unzip the file.

        Args:
            zip_link (str): The link to the zip file.

        Returns:
            None
        """
        if self._find_scraper_dir():
            info("=> Scraper already unzipped. Skipping unzip.")
            return

        r = safe_http_get(
            zip_link,
            timeout=HTTP_TIMEOUT,
            max_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
            requester=requests.get,
        )
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            safe_extract_zip(zf, Path.cwd())

    def build_scraper(self) -> None:
        """
        Build the scraper.

        Returns:
            None
        """
        binary_name = (
            "google-maps-scraper.exe"
            if platform.system() == "Windows"
            else "google-maps-scraper"
        )
        if os.path.exists(binary_name):
            print(colored("=> Scraper already built. Skipping build.", "blue"))
            return

        scraper_dir = self._find_scraper_dir()
        if not scraper_dir:
            raise FileNotFoundError(
                "Could not locate extracted google-maps-scraper directory."
            )

        subprocess.run(["go", "mod", "download"], cwd=scraper_dir, check=True)
        subprocess.run(["go", "build"], cwd=scraper_dir, check=True)

        built_binary = os.path.join(scraper_dir, binary_name)
        if not os.path.exists(built_binary):
            raise FileNotFoundError(f"Expected built scraper binary at: {built_binary}")

        os.replace(built_binary, binary_name)

    def run_scraper_with_args_for_30_seconds(
        self, args: list[str] | tuple[str, ...] | str, timeout=300
    ) -> None:
        """
        Run the scraper with the specified arguments for 30 seconds.

        Args:
            args (list[str] | tuple[str, ...] | str): The arguments to run the scraper with.
            timeout (int): The time to run the scraper for.

        Returns:
            None
        """
        info(" => Running scraper...")
        binary_name = (
            "google-maps-scraper.exe"
            if platform.system() == "Windows"
            else "google-maps-scraper"
        )
        if isinstance(args, str):
            arg_list = shlex.split(args)
        elif isinstance(args, (list, tuple)):
            arg_list = [str(arg) for arg in args]
        else:
            raise TypeError(f"Expected args to be str, list, or tuple, got {type(args).__name__}")
        command = [os.path.join(os.getcwd(), binary_name)] + arg_list
        try:
            scraper_process = subprocess.run(command, timeout=float(timeout))

            if scraper_process.returncode == 0:
                print(colored("=> Scraper finished successfully.", "green"))
            else:
                print(colored("=> Scraper finished with an error.", "red"))
        except subprocess.TimeoutExpired:
            print(colored("=> Scraper timed out.", "red"))
        except Exception as e:
            print(colored("An error occurred while running the scraper:", "red"))
            print(str(e))

    def get_items_from_file(self, file_name: str) -> list:
        """
        Read and return items from a file.

        Args:
            file_name (str): The name of the file to read from.

        Returns:
            list: The items from the file.
        """
        # Read and return items from a file
        with open(file_name, "r", errors="ignore") as f:
            items = f.readlines()
            items = [item.strip() for item in items[1:]]
            return items

    def set_email_for_website(self, index: int, website: str, output_file: str):
        """Extracts an email address from a website and updates a CSV file with it.

        This method sends a GET request to the specified website, searches for the
        first email address in the HTML content, and appends it to the specified
        row in a CSV file. If no email address is found, no changes are made to
        the CSV file.

        Args:
            index (int): The row index in the CSV file where the email should be appended.
            website (str): The URL of the website to extract the email address from.
            output_file (str): The path to the CSV file to update with the extracted email."""
        # Extract and set an email for a website
        email = ""

        r = safe_http_get(
            website,
            timeout=HTTP_TIMEOUT,
            max_bytes=DEFAULT_MAX_HTTP_BYTES,
            requester=requests.get,
        )
        if r.status_code == 200:
            # Define a regular expression pattern to match email addresses
            email_pattern = r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,7}\b"

            # Find all email addresses in the HTML string
            email_addresses = re.findall(email_pattern, r.text)

            email = email_addresses[0] if len(email_addresses) > 0 else ""

        if email:
            print(f"=> Setting email {email} for website {website}")
            with open(output_file, "r", encoding="utf-8", newline="", errors="ignore") as csvfile:
                csvreader = csv.reader(csvfile)
                items = list(csvreader)
                items[index].append(email)

            with open(output_file, "w", encoding="utf-8", newline="", errors="ignore") as csvfile:
                csvwriter = csv.writer(csvfile)
                csvwriter.writerows(items)

        return email

    def start(self) -> None:
        """
        Start the outreach process.

        Returns:
            None
        """
        # Check if go is installed
        if not self.is_go_installed():
            error("Go is not installed. Please install go and try again.")
            return

        # Unzip the scraper
        self.unzip_file(get_google_maps_scraper_zip_url())

        # Build the scraper
        self.build_scraper()

        # Write the niche to a file
        with open("niche.txt", "w") as f:
            f.write(self.niche)

        output_path = get_results_cache_path()
        message_subject = get_outreach_message_subject()
        message_body = get_outreach_message_body_file()

        # Run
        self.run_scraper_with_args_for_30_seconds(
            ["-input", "niche.txt", "-results", str(output_path)],
            timeout=get_scraper_timeout(),
        )

        if not os.path.exists(output_path):
            error(
                f" => Scraper output not found at {output_path}. Check scraper logs and configuration."
            )
            os.remove("niche.txt")
            return

        # Get the items from the file
        items = self.get_items_from_file(output_path)
        success(f" => Scraped {len(items)} items.")

        # Remove the niche file
        os.remove("niche.txt")

        time.sleep(2)

        # Create a yagmail SMTP client outside the loop
        yag = yagmail.SMTP(
            user=self.email_creds["username"],
            password=self.email_creds["password"],
            host=self.email_creds["smtp_server"],
            port=self.email_creds["smtp_port"],
        )

        # Get the email for each business
        for index, item in enumerate(items, start=1):
            try:
                # Check if the item"s website is valid
                website = ""
                for candidate in item.split(","):
                    cleaned = candidate.strip()
                    if not cleaned.startswith(("http://", "https://")):
                        continue
                    try:
                        validate_http_url(cleaned)
                        website = cleaned
                        break
                    except ValueError:
                        continue
                if website != "":
                    test_r = safe_http_get(
                        website,
                        timeout=HTTP_TIMEOUT,
                        max_bytes=DEFAULT_MAX_HTTP_BYTES,
                        requester=requests.get,
                    )
                    if test_r.status_code == 200:
                        extracted_email = self.set_email_for_website(
                            index, website, output_path
                        )

                        # Send emails using the existing SMTP connection
                        receiver_email = extracted_email or item.split(",")[-1]

                        if "@" not in receiver_email:
                            warning(f" => No email provided. Skipping...")
                            continue

                        company_name = item.split(",")[0]
                        subject = message_subject.replace(
                            "{{COMPANY_NAME}}", company_name
                        )
                        with open(message_body, "r") as f:
                            body = f.read().replace("{{COMPANY_NAME}}", company_name)

                        info(f" => Sending email to {receiver_email}...")

                        yag.send(
                            to=receiver_email,
                            subject=subject,
                            contents=body,
                        )

                        success(f" => Sent email to {receiver_email}")
                    else:
                        warning(f" => Website {website} is invalid. Skipping...")
            except Exception as err:
                error(f" => Error: {err}...")
                continue
