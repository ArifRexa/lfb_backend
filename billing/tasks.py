"""
Celery tasks for billing app.
Handles email notifications for bills.
"""
from celery import shared_task
import logging
from django.core.mail import EmailMultiAlternatives
from django.conf import settings
from app.utils import format_money
from billing.models import Bill, PayableBill, QBOWebhookLog
from datetime import datetime
from billing.integrations.quickbooks import get_qbo_client, vendor_get_or_create
logger = logging.getLogger(__name__)
from django.utils import timezone
from quickbooks.objects.bill import  Bill as QickbooksBill, Ref
from quickbooks.objects.detailline import (
    AccountBasedExpenseLine,
    AccountBasedExpenseLineDetail,
)
from datetime import date

@shared_task(name="billing.recurring_quickbooks")
def recurring_quickbooks():
    try:
        todays_recurring_payable_list = PayableBill.objects.filter(is_recurring=True, run_day=date.today().day)
        print(f"Recurring Quickbooks Task: Found {todays_recurring_payable_list.count()} bills created today.")
        qb_client = get_qbo_client()
        logger.info("quickbook client has created", qb_client)
        logger.info(f"Recurring Quickbooks Task: Found {todays_recurring_payable_list.count()} bills created today.")
        for payable_bill in todays_recurring_payable_list:

            if payable_bill.end_date and date.today() > payable_bill.end_date:
                payable_bill.is_recurring = False
                payable_bill.save()
                logger.info(f"Recurring Quickbooks Task: Skipping bill {payable_bill.id} as it has passed its end date.")
                continue

            bill = QickbooksBill()
            payable_instance = PayableBill.objects.get(pk=payable_bill.pk)
            payable_instance.pk = None

            

            vendor = vendor_get_or_create(qb_client=qb_client, payable_bill=payable_bill)
            bill.VendorRef = Ref()
            bill.VendorRef.value = vendor.Id

            line_items = payable_bill.line_items
            bill_lines = []
            for line_item in line_items:
                line = AccountBasedExpenseLine()
                line.Amount = (line_item.get("amount", 0.00))
                line.Description = line_item.get("description", "")

                line.AccountBasedExpenseLineDetail = AccountBasedExpenseLineDetail()
                line.AccountBasedExpenseLineDetail.AccountRef = Ref()
                line.AccountBasedExpenseLineDetail.AccountRef.value = line_item.get("express_account", "70")

                bill_lines.append(line)

            bill.Line = bill_lines
            bill.save(qb=qb_client)
            
            payable_instance.is_recurring = False
            payable_instance.parent = payable_bill
            payable_instance.qbo_id = bill.Id
            payable_instance.save()
            print(bill.Id)
    except Exception as e:
        logger.error(f"Error in recurring_quickbooks task: {str(e)}")
        print(f"Error in recurring_quickbooks task: {str(e)}")
        qb_log_instance = QBOWebhookLog()
        qb_log_instance.failed_at = timezone.now()
        qb_log_instance.error_msg = str(e)
        qb_log_instance.save()



@shared_task(name='billing.send_bill_email')
def send_bill_email_task(bill_id, recipient_email, recipient_name, bill_pdf_url):
    """
    Send bill PDF to client via email.

    Args:
        bill_id: ID of the Bill instance
        recipient_email: Client email address
        recipient_name: Client name
        bill_pdf_url: URL to the bill PDF file

    Returns:
        dict: Status and result message
    """

    logger.info(f"Starting email task for bill ID: {bill_id}")

    try:
        # Get bill instance
        bill = Bill.objects.get(id=bill_id)

        # Email subject
        subject = f"Invoice {bill.code} - Payment Due"

        # HTML email template
        html_body = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f4f4f4;">
    <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color: #f4f4f4; padding: 20px 0;">
        <tr>
            <td align="center">
                <!-- Main Container -->
                <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="600" style="background-color: #ffffff; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.1); overflow: hidden;">

                    <!-- Header -->
                    <tr>
                        <td style="background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); padding: 40px 30px; text-align: center;">
                            <h1 style="margin: 0; color: #ffffff; font-size: 32px; font-weight: 600;">📄 Invoice</h1>
                            <p style="margin: 10px 0 0 0; color: #ffffff; font-size: 16px; opacity: 0.95;">{bill.code}</p>
                        </td>
                    </tr>

                    <!-- Content -->
                    <tr>
                        <td style="padding: 40px 30px;">
                            <p style="font-size: 18px; color: #333333; margin: 0 0 20px 0;">Dear {recipient_name},</p>

                            <p style="font-size: 15px; color: #555555; line-height: 1.6; margin: 0 0 25px 0;">
                                Thank you for your business! Please find your invoice details below.
                                The complete invoice PDF is attached to this email.
                            </p>

                            <!-- Invoice Details Box -->
                            <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color: #f8f9fa; border-left: 4px solid #667eea; border-radius: 4px; margin: 25px 0;">
                                <tr>
                                    <td style="padding: 20px;">
                                        <h2 style="margin: 0 0 15px 0; font-size: 16px; color: #667eea; font-weight: 600;">Invoice Details</h2>

                                        <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="border-collapse: collapse;">
                                            <tr>
                                                <td style="padding: 10px 0; border-bottom: 1px solid #e9ecef;">
                                                    <span style="font-weight: 600; color: #495057;">Invoice Number:</span>
                                                </td>
                                                <td align="right" style="padding: 10px 0; border-bottom: 1px solid #e9ecef;">
                                                    <span style="color: #333333;">{bill.code}</span>
                                                </td>
                                            </tr>
                                            <tr>
                                                <td style="padding: 10px 0; border-bottom: 1px solid #e9ecef;">
                                                    <span style="font-weight: 600; color: #495057;">Issue Date:</span>
                                                </td>
                                                <td align="right" style="padding: 10px 0; border-bottom: 1px solid #e9ecef;">
                                                    <span style="color: #333333;">{bill.bill_date.strftime('%B %d, %Y')}</span>
                                                </td>
                                            </tr>
                                            <tr>
                                                <td style="padding: 10px 0; border-bottom: 1px solid #e9ecef;">
                                                    <span style="font-weight: 600; color: #495057;">Due Date:</span>
                                                </td>
                                                <td align="right" style="padding: 10px 0; border-bottom: 1px solid #e9ecef;">
                                                    <span style="color: #333333;">{bill.due_date.strftime('%B %d, %Y') if bill.due_date else 'Upon Receipt'}</span>
                                                </td>
                                            </tr>
                                            <tr>
                                                <td style="padding: 10px 0; border-bottom: 1px solid #e9ecef;">
                                                    <span style="font-weight: 600; color: #495057;">Subtotal:</span>
                                                </td>
                                                <td align="right" style="padding: 10px 0; border-bottom: 1px solid #e9ecef;">
                                                    <span style="color: #333333;">${format_money(bill.subtotal)}</span>
                                                </td>
                                            </tr>
                                            <tr>
                                                <td style="padding: 10px 0; border-bottom: 2px solid #667eea;">
                                                    <span style="font-weight: 600; color: #495057;">Tax:</span>
                                                </td>
                                                <td align="right" style="padding: 10px 0; border-bottom: 2px solid #667eea;">
                                                    <span style="color: #333333;">${format_money(bill.tax_amount)}</span>
                                                </td>
                                            </tr>
                                            <tr>
                                                <td style="padding: 15px 0 0 0;">
                                                    <span style="font-weight: 700; color: #333333; font-size: 18px;">Total Amount:</span>
                                                </td>
                                                <td align="right" style="padding: 15px 0 0 0;">
                                                    <span style="font-weight: 700; color: #667eea; font-size: 24px;">${format_money(bill.total_amount)}</span>
                                                </td>
                                            </tr>
                                        </table>
                                    </td>
                                </tr>
                            </table>

                            {f'''
                            <!-- Notes Box -->
                            <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color: #fff3cd; border-left: 4px solid #ffc107; border-radius: 4px; margin: 20px 0;">
                                <tr>
                                    <td style="padding: 15px;">
                                        <p style="margin: 0; font-size: 14px; color: #856404;">
                                            <strong>Note:</strong> {bill.notes}
                                        </p>
                                    </td>
                                </tr>
                            </table>
                            ''' if bill.notes else ''}

                            <!-- Attachment Notice -->
                            <table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color: #d1ecf1; border-left: 4px solid #17a2b8; border-radius: 4px; margin: 20px 0;">
                                <tr>
                                    <td style="padding: 15px;">
                                        <p style="margin: 0; font-size: 14px; color: #0c5460;">
                                            📎 <strong>Attachment:</strong> Your detailed invoice PDF is attached to this email.
                                        </p>
                                    </td>
                                </tr>
                            </table>

                            <p style="font-size: 15px; color: #555555; line-height: 1.6; margin: 25px 0 30px 0;">
                                If you have any questions about this invoice, please don't hesitate to contact us.
                                We appreciate your prompt payment.
                            </p>

                            <p style="font-size: 15px; color: #333333; margin: 0;">
                                Best regards,<br>
                                <strong style="color: #667eea;">LFB Team</strong>
                            </p>
                        </td>
                    </tr>

                    <!-- Footer -->
                    <tr>
                        <td style="background-color: #f8f9fa; padding: 25px 30px; text-align: center; border-top: 1px solid #e9ecef;">
                            <p style="margin: 0 0 5px 0; font-size: 16px; color: #333333; font-weight: 600;">LFB - Learn From Best</p>
                            <p style="margin: 5px 0; font-size: 13px; color: #6c757d;">This is an automated email. Please do not reply directly to this message.</p>
                            <p style="margin: 10px 0 0 0; font-size: 12px; color: #adb5bd;">© 2026 LFB. All rights reserved.</p>
                        </td>
                    </tr>

                </table>
            </td>
        </tr>
    </table>
</body>
</html>
        """.strip()

        # Plain text fallback
        text_body = f"""
Dear {recipient_name},

Please find attached your invoice {bill.code}.

Invoice Details:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Invoice Number: {bill.code}
Issue Date:     {bill.bill_date.strftime('%B %d, %Y')}
Due Date:       {bill.due_date.strftime('%B %d, %Y') if bill.due_date else 'Upon Receipt'}
Subtotal:       ${format_money(bill.subtotal)}
Tax:            ${format_money(bill.tax_amount)}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TOTAL AMOUNT:   ${format_money(bill.total_amount)}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{f'Note: {bill.notes}' if bill.notes else ''}

📎 Your detailed invoice PDF is attached to this email.

If you have any questions about this invoice, please don't hesitate to contact us.
We appreciate your prompt payment.

Thank you for your business!

Best regards,
LFB Team

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
LFB - Learn From Best
This is an automated email.
© 2026 LFB. All rights reserved.
        """.strip()

        # Create email with HTML
        email = EmailMultiAlternatives(
            subject=subject,
            body=text_body,  # Plain text fallback
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[recipient_email],
        )

        # Attach HTML version
        email.attach_alternative(html_body, "text/html")

        # Attach PDF from URL (download from S3)
        if bill_pdf_url:
            import requests
            pdf_response = requests.get(bill_pdf_url)
            if pdf_response.status_code == 200:
                email.attach(
                    filename=f"Invoice_{bill.code}.pdf",
                    content=pdf_response.content,
                    mimetype='application/pdf'
                )

        # Send email
        email.send(fail_silently=False)

        logger.info(f"Email sent successfully for bill {bill.code} to {recipient_email}")

        return {
            'status': 'success',
            'bill_id': bill_id,
            'bill_code': bill.code,
            'recipient': recipient_email,
            'message': 'Email sent successfully'
        }

    except Bill.DoesNotExist:
        logger.error(f"Bill with ID {bill_id} not found")
        return {
            'status': 'error',
            'bill_id': bill_id,
            'message': 'Bill not found'
        }

    except Exception as e:
        logger.error(f"Failed to send email for bill {bill_id}: {str(e)}")
        return {
            'status': 'error',
            'bill_id': bill_id,
            'message': str(e)
        }
