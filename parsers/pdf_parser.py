import os
import pandas as pd
import pdfplumber
from dotenv import load_dotenv
import re
from datetime import datetime

load_dotenv()  # Load environment variables from .env


def parse_pdf(input_file, bank_country_code, password=None):
    with pdfplumber.open(input_file, password=password) as pdf:
        if len(pdf.pages) > 0:
            # PBB introduced a different statement layout in July 2026.  Its
            # signed Amount column is more reliable to parse from text than
            # from pdfplumber's inferred table grid.
            if bank_country_code == "PBB_MY" and any(
                "Transaction History - PLUS SAVINGS ACCT" in (page.extract_text() or "")
                for page in pdf.pages
            ):
                return pbb_plus_savings_formatter(pdf)

            # print(f"Number of pages: {len(pdf.pages)}")
            headers = pdf.pages[0].extract_table()[0] if pdf.pages[0].extract_table() else []
            # print(f"Headers: {headers}")  # Headers

            array_data = []
            for i in range(len(pdf.pages)):
                # print(f"Page {i + 1}:") 
                page = pdf.pages[i]

                table = page.extract_table()
                # print(f"\ntable: {table}")  # Tables
                if table is None:
                    print(f"No table found on page {i + 1}. Skipping...")
                    continue

                match bank_country_code:
                    case "CIMB_SG":
                        # Alternatively try extracting text first
                        text = page.extract_text()
                        # print(text)                
                        df_cimb_sg = cimb_sg_formatter(text)  # Format CIMB SG transactions  
                        if df_cimb_sg.empty:
                            print(f"No transactions found on page {i + 1}. Skipping...")
                            continue
                        headers = df_cimb_sg.columns.tolist()  # Get headers from the formatted DataFrame
                        transactions = df_cimb_sg.values.tolist()  # Get transactions from the formatted DataFrame
                    case _:
                        transactions = table[1:] if table[0] == headers else table # prevent header duplication

                array_data += transactions

            df = pd.DataFrame(array_data)

            headers = [header.strip()
                            .replace('\n', '_')
                            .replace(' ', '_')
                            .upper() for header in headers]  # Clean header
            df.columns = headers
            # print(df)
            return df
        return pd.DataFrame()  # Return an empty DataFrame if no pages are found


def pbb_plus_savings_formatter(pdf):
    """Parse PBB's PLUS SAVINGS statement into the final application schema.

    The statement displays transactions newest-first with a signed ``Amount``
    and a separate ``Current Balance``.  A record can span several lines, so
    the parser groups every line from a date through the next date before
    removing the two right-hand monetary values.
    """
    currency_marker = re.compile(r"(?<!\w)(-?)RM\b")
    decimal_amount = re.compile(r"(?<!\d)([\d,]+\.\d{2})(?!\d)")
    transaction_date = re.compile(r"\b(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})\b")
    footer = re.compile(
        r"\b(?:Note:|This is a computer generated receipt|Public Bank Berhad|"
        r"Public Islamic Bank Berhad)\b",
        re.IGNORECASE,
    )
    rows = []

    for page in pdf.pages:
        text = page.extract_text(x_tolerance=2, y_tolerance=3) or ""
        all_markers = list(currency_marker.finditer(text))

        # The visual order of each PBB row is:
        #   description + RM markers, then Date, then description continuation
        #   + the amount/balance values.  Splitting at a date therefore joins
        # the end of one transaction to the beginning of the next.  The two
        # RM markers are the stable row boundary instead.
        for index in range(0, len(all_markers) - 1, 2):
            transaction_marker, balance_marker = all_markers[index:index + 2]
            next_start = (
                all_markers[index + 2].start()
                if index + 2 < len(all_markers)
                else len(text)
            )
            block_after_markers = text[balance_marker.end():next_start]
            if footer.search(block_after_markers):
                block_after_markers = block_after_markers[:footer.search(block_after_markers).start()]

            date_match = transaction_date.search(block_after_markers)
            if not date_match:
                continue

            decimal_values = list(decimal_amount.finditer(block_after_markers))
            if len(decimal_values) < 2:
                continue
            transaction_amount, balance_amount = decimal_values[:2]
            amount = float(transaction_amount.group(1).replace(',', ''))
            if transaction_marker.group(1) == '-':
                amount = -amount
            balance = float(balance_amount.group(1).replace(',', ''))
            if balance_marker.group(1) == '-':
                balance = -balance

            line_start = text.rfind('\n', 0, transaction_marker.start()) + 1
            description_prefix = text[line_start:transaction_marker.start()]
            description_suffix = block_after_markers[
                date_match.end():transaction_amount.start()
            ]
            description = f"{description_prefix} {description_suffix}"
            description = re.sub(r"\s+", " ", description).strip()
            if not description:
                continue

            rows.append({
                "date": date_match.group(1),
                "description": description,
                "bank_type": "PBB",
                "currency": "MYR",
                "amount": amount,
                "balance": balance,
                "status": pd.NA,
                "transactionType": pd.NA,
            })

    return pd.DataFrame(
        rows,
        columns=[
            "date", "description", "bank_type", "currency", "amount",
            "balance", "status", "transactionType",
        ],
    )

def cimb_sg_formatter(text):
    # Step 1: Locate the header line
    header_match = re.search(r'^.*DATE.*TRANSACTION DETAILS.*$', text, re.MULTILINE | re.IGNORECASE)    
    # header_line = header_match.group(0) if header_match else ""
    header_line = header_match.group(0) if header_match else None  # Return an empty DataFrame if no header found
    if not header_line:
        print("No header line found in the text.")
        return pd.DataFrame()
    header_parts = header_line.split()
    final_header = [header_parts[0], ' '.join(header_parts[1:3]), *header_parts[3:]]
    # print(f"\ncolumns_line:\n{final_header}")  # Debugging: print the header line

    # Step 2: Extract everything starting from the first line with a date
    start_match = re.search(r'^\d{2} [A-Za-z]{3} .+', text, flags=re.MULTILINE)

    # Step 3: Extract only the transaction section
    transaction_section = ""
    if start_match:
        start_pos = start_match.start()
        transaction_section = text[start_pos:]

        # Optionally, stop at the disclaimer or any line that marks the end of transactions
        # e.g., line that contains "Please check through your statement" or "Deposit Insurance Scheme"
        stop_match = re.search(r'(?m)^Pleasecheckthroughyourstatement|^Deposit Insurance Scheme|^Balance carried forward|^D D DDD D D DD D D D', transaction_section)
        if stop_match:
            transaction_section = transaction_section[:stop_match.start()]

    # Step 4: Combine header + transaction block
    transaction_records = header_line + "\n" + transaction_section.strip()
    # print(f"\ntransaction_records representation:\n{repr(transaction_records)}")  # Debugging: print the text content

    transaction_records = transaction_records.split('\n')[1:] # Skip the header line
    # print(f"\transaction_records length:\n{len(transaction_records)}\n")
    # print(f"\transaction_records Result:\n{transaction_records}\n")

    date_pattern = r"\d{2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
    desc_pattern = r"^(.*?)\s+\d{1,3}(?:,\d{3})*\.\d{2}"
    amount_pattern = r"\d{1,3}(?:,\d{3})*\.\d{2}"
    df = pd.DataFrame(columns=final_header)

    prev_amount = 0 #Use to calculate the difference in amounts
    prev_date = None # Use to keep track of the last date for records without a date

    for i, line in enumerate(transaction_records):
        if line.strip() == "": # Skip empty lines
            continue

        str_date = re.findall(date_pattern, line)
        if len(str_date) > 0:
            # new record with date
            str_without_date = re.sub(date_pattern, "", line)

            # Extract everything before the FIRST amount (e.g., "Service Fee")
            #    - Use \s+ to ensure the amount is separated by whitespace            
            desc_match = re.search(desc_pattern, str_without_date)
            str_desc = desc_match.group(1).strip()

            str_amounts = str_without_date.replace(desc_match.group(1).strip(), "").replace(",", "")
            str_amount_lists = str_amounts.split()
            num_amount_lists = [float(num.replace(',', '')) for num in str_amount_lists]           
            amount = num_amount_lists[-1] - prev_amount
        else:
            str_amount_lists = re.findall(amount_pattern, line)
            if len(str_amount_lists) > 0:
                # if no date but got amount, then it is a new record 
                str_date = [prev_date]
                desc_match = re.search(desc_pattern, line)
                str_desc = desc_match.group(1).strip()                
                num_amount_lists = [float(num.replace(',', '')) for num in str_amount_lists]        
                amount = num_amount_lists[-1] - prev_amount           
            else:
                # if no date and no amount, then it is the desc for the previous record
                str_desc = line.strip()
                df.at[df.index[-1], 'TRANSACTION DETAILS'] += f' {str_desc}' # Append to the previous record's description
                continue #skip to next iteration, since its the leftover desc for the previous record

        new_row = {
            'DATE': [str_date[0]],
            'TRANSACTION DETAILS': [str_desc],
            'WITHDRAWAL': [amount if len(num_amount_lists) > 0 and amount < 0 else 0],
            'DEPOSIT': [amount if len(num_amount_lists) > 0 and amount > 0 else 0],
            'BALANCE': [num_amount_lists[-1]]
        }        

        df = pd.concat([df, pd.DataFrame(new_row)], ignore_index=True)
        if len(num_amount_lists) > 0:
            prev_amount = num_amount_lists[-1]           
        prev_date = str_date[0]          
    # print(df)
    return df