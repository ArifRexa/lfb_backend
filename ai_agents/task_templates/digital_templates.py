"""
Task templates for Digital projects.

Includes templates for:
- Website
- Email Template
- Presentation
"""

DIGITAL_WEBSITE_TEMPLATE = {
    "work_type": "Website",
    "description": "Template for website development projects",
    "main_tasks": [
        {
            "order": 1,
            "name": "Discovery & Planning",
            "description_template": """Define website requirements and plan structure:

**Discovery Activities:**
- Understand business goals and target audience
- Define website purpose and key features
- Identify content requirements
- Review competitor websites

**Planning Deliverables:**
- Sitemap (page structure)
- Feature list
- Technical requirements
- Timeline aligned with {desired_due_date}

**Key Questions:**
- Number of pages needed?
- E-commerce functionality?
- CMS requirements?
- Integrations needed (forms, analytics, etc.)?""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Define requirements",
                    "description": "Document business goals, features, and technical requirements",
                    "priority": 1
                },
                {
                    "name": "Create sitemap",
                    "description": "Map out page structure and navigation hierarchy",
                    "priority": 1
                },
                {
                    "name": "Define features",
                    "description": "List all required features and functionalities",
                    "priority": 1
                }
            ]
        },
        {
            "order": 2,
            "name": "Design Phase",
            "description_template": """Design website UI/UX:

**Wireframing:**
- Create wireframes for key pages
- Define layout structure
- Plan user flow

**Visual Design:**
- Design homepage mockup
- Design key inner pages
- Create responsive designs (desktop, tablet, mobile)
- Apply brand guidelines

**Design Review:**
- Present mockups to client
- Iterate based on feedback

**Deliverable:**
- High-fidelity mockups for all pages
- Style guide (colors, fonts, components)""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create wireframes",
                    "description": "Design low-fidelity wireframes for page layouts",
                    "priority": 1
                },
                {
                    "name": "Design mockups",
                    "description": "Create high-fidelity designs for all pages",
                    "priority": 1
                },
                {
                    "name": "Design UI/UX",
                    "description": "Design user interface and plan user experience flows",
                    "priority": 1
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Design Approval",
            "description_template": """Present website design for client approval:

**Presentation:**
- Present all page designs
- Walk through user experience
- Explain design decisions
- Show responsive versions

**Feedback Collection:**
- Collect client feedback
- Document requested changes
- Clarify any questions

**Approval:**
- Get sign-off on final design
- Confirm ready for development""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 4,
            "name": "Development",
            "description_template": """Develop website based on approved designs:

**Frontend Development:**
- Build HTML/CSS/JavaScript
- Implement responsive design
- Ensure cross-browser compatibility
- Optimize for performance

**Backend Development:**
- Set up server/hosting environment
- Develop backend functionality
- Set up database if needed
- Implement APIs/integrations

**CMS Setup:**
- Configure content management system
- Create custom fields/templates
- Set up user roles

**Development Standards:**
- Clean, maintainable code
- SEO-friendly structure
- Accessibility compliance
- Security best practices""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Frontend development",
                    "description": "Build responsive frontend with HTML/CSS/JavaScript",
                    "priority": 1
                },
                {
                    "name": "Backend development",
                    "description": "Develop server-side functionality and database",
                    "priority": 1
                },
                {
                    "name": "CMS setup",
                    "description": "Configure content management system and templates",
                    "priority": 2
                }
            ]
        },
        {
            "order": 5,
            "name": "Content Integration",
            "description_template": """Add content to website:

**Content Addition:**
- Add all text content
- Upload and optimize images
- Add videos/media
- Populate all pages

**Content Optimization:**
- Optimize images for web
- Add alt text for accessibility
- Configure SEO metadata
- Test all links

**Quality Check:**
- Proofread all content
- Verify formatting
- Test media playback""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Add content",
                    "description": "Populate all pages with text, images, and media",
                    "priority": 1
                },
                {
                    "name": "Optimize images",
                    "description": "Compress and optimize all images for web performance",
                    "priority": 1
                }
            ]
        },
        {
            "order": 6,
            "name": "Testing",
            "description_template": """Comprehensive website testing:

**Functional Testing:**
- Test all features and interactions
- Test forms and submissions
- Test e-commerce functionality (if applicable)
- Test integrations

**Cross-Browser Testing:**
- Chrome, Firefox, Safari, Edge
- Mobile browsers (iOS Safari, Chrome Mobile)

**Device Testing:**
- Desktop (various screen sizes)
- Tablet (iPad, Android tablets)
- Mobile (iPhone, Android phones)

**Performance Testing:**
- Page load speed
- Image optimization
- Mobile performance

**QA Checklist:**
- All links work
- Forms submit correctly
- Images load properly
- Responsive design works
- No console errors""",
            "priority": 1,
            "depends_on_order": 5,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Browser testing",
                    "description": "Test website across all major browsers",
                    "priority": 1
                },
                {
                    "name": "Mobile testing",
                    "description": "Test responsive design on mobile devices",
                    "priority": 1
                },
                {
                    "name": "QA review",
                    "description": "Complete full QA checklist and fix issues",
                    "priority": 1
                }
            ]
        },
        {
            "order": 7,
            "name": "Client UAT",
            "description_template": """Client user acceptance testing:

**UAT Phase:**
- Provide client with staging site access
- Client tests all functionality
- Client reviews content
- Collect feedback and bug reports

**Issue Resolution:**
- Address client-reported issues
- Make requested adjustments
- Re-test fixes

**Final Approval:**
- Get client sign-off for launch""",
            "priority": 1,
            "depends_on_order": 6,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 8,
            "name": "Launch & Handoff",
            "description_template": """Deploy website and complete handoff:

**Pre-Launch:**
- Final backup of staging site
- Configure production environment
- Set up SSL certificate
- Configure domain/DNS

**Launch:**
- Deploy to production server
- Verify all functionality works
- Monitor for issues

**Post-Launch:**
- Submit to search engines
- Set up analytics tracking
- Configure uptime monitoring

**Client Handoff:**
- Provide CMS training
- Deliver documentation
- Provide login credentials
- Offer support period

**Documentation:**
- User manual for CMS
- Technical documentation
- Maintenance guidelines

**Deliverables:**
- Live website
- Admin access
- Documentation
- Source files""",
            "priority": 1,
            "depends_on_order": 7,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Deploy to production",
                    "description": "Migrate website to live server and configure domain",
                    "priority": 1
                },
                {
                    "name": "Provide training",
                    "description": "Train client on CMS and website management",
                    "priority": 1
                },
                {
                    "name": "Deliver documentation",
                    "description": "Provide user manual and technical documentation",
                    "priority": 2
                }
            ]
        }
    ]
}


DIGITAL_EMAIL_TEMPLATE = {
    "work_type": "Email Template",
    "description": "Template for email template design and development",
    "main_tasks": [
        {
            "order": 1,
            "name": "Requirements & Content",
            "description_template": """Define email template requirements:

**Email Purpose:**
- Newsletter, promotional, transactional, etc.
- Target audience
- Key message/call-to-action

**Content Collection:**
- Gather copy/text
- Collect images and graphics
- Get branding assets (logo, colors, fonts)

**Technical Requirements:**
- Email clients to support (Gmail, Outlook, Apple Mail, etc.)
- Mobile responsiveness needed?
- Dynamic content requirements?

**Deliverable:**
- Content document
- Technical specifications""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Define email purpose",
                    "description": "Clarify email type, audience, and goals",
                    "priority": 1
                },
                {
                    "name": "Gather content and images",
                    "description": "Collect all copy, images, and brand assets",
                    "priority": 1
                },
                {
                    "name": "Identify email client targets",
                    "description": "Determine which email clients must be supported",
                    "priority": 1
                }
            ]
        },
        {
            "order": 2,
            "name": "Design Template",
            "description_template": """Design email template:

**Design Creation:**
- Create email template design
- Apply brand guidelines
- Design for mobile and desktop
- Plan responsive layout

**Design Considerations:**
- Email-safe fonts
- Optimized image sizes
- Clear call-to-action
- Accessible design

**Deliverable:**
- Email template mockup (desktop and mobile views)""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create design mockup",
                    "description": "Design email template following brand guidelines",
                    "priority": 1
                },
                {
                    "name": "Ensure responsive design",
                    "description": "Design mobile-friendly responsive layout",
                    "priority": 1
                }
            ]
        },
        {
            "order": 3,
            "name": "HTML Development",
            "description_template": """Code email template in HTML:

**Email HTML Coding:**
- Use table-based layout (email-safe)
- Inline CSS for compatibility
- Responsive media queries
- Fallbacks for unsupported features

**Email Best Practices:**
- Keep code clean and simple
- Optimize images
- Use email-safe fonts with fallbacks
- Test alt text for images

**Deliverable:**
- Fully coded HTML email template""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Code HTML/CSS",
                    "description": "Build email template with table-based layout and inline CSS",
                    "priority": 1
                },
                {
                    "name": "Test across email clients",
                    "description": "Test template in Gmail, Outlook, Apple Mail, and mobile clients",
                    "priority": 1
                }
            ]
        },
        {
            "order": 4,
            "name": "Client Review & Testing",
            "description_template": """Present template and conduct testing:

**Client Review:**
- Send test email to client
- Show desktop and mobile versions
- Collect feedback

**Testing:**
- Test in major email clients
- Test on mobile devices
- Verify all links work
- Check image rendering
- Test spam score

**Email Clients to Test:**
- Gmail (web, iOS, Android)
- Outlook (desktop, web)
- Apple Mail (macOS, iOS)
- Yahoo Mail
- Other clients as specified

**Deliverable:**
- Test results and feedback incorporated""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 5,
            "name": "Final Delivery",
            "description_template": """Deliver final email template:

**Final Files:**
- HTML email template file
- Standalone images (hosted)
- Text version (fallback)

**Documentation:**
- Implementation guide
- Image hosting instructions
- Dynamic content placeholders (if applicable)
- Testing checklist

**Integration Support:**
- Provide ESP integration notes (Mailchimp, SendGrid, etc.)
- Answer technical questions

**Deliverables:**
- HTML template file
- All assets
- Implementation documentation""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Provide HTML files",
                    "description": "Deliver final HTML template and assets",
                    "priority": 1
                },
                {
                    "name": "Create implementation guide",
                    "description": "Document how to use template in email service provider",
                    "priority": 1
                }
            ]
        }
    ]
}


DIGITAL_PRESENTATION_TEMPLATE = {
    "work_type": "Presentation",
    "description": "Template for PowerPoint, Keynote, or Google Slides presentations",
    "main_tasks": [
        {
            "order": 1,
            "name": "Content Gathering",
            "description_template": """Collect presentation content and requirements:

**Content Collection:**
- Presentation purpose and audience
- Gather all content (text, data, talking points)
- Collect images, charts, and graphics
- Get brand assets (logo, colors, fonts)

**Presentation Structure:**
- Define number of slides
- Outline presentation flow
- Identify key sections

**Deliverable:**
- Content document with outline
- All assets organized""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Collect content",
                    "description": "Gather all text, data, images, and assets",
                    "priority": 1
                },
                {
                    "name": "Define structure",
                    "description": "Outline presentation flow and slide count",
                    "priority": 1
                }
            ]
        },
        {
            "order": 2,
            "name": "Design & Layout",
            "description_template": """Design presentation slides:

**Master Slide Design:**
- Create branded master slides
- Design title slide
- Design content slide templates
- Create section dividers

**Slide Design:**
- Design individual slides
- Create charts and infographics
- Integrate images and graphics
- Ensure visual consistency

**Design Principles:**
- Apply brand guidelines
- Clear hierarchy
- Readable fonts
- Effective use of visuals

**Deliverable:**
- Fully designed presentation""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create master slides",
                    "description": "Design branded master slide templates",
                    "priority": 1
                },
                {
                    "name": "Design individual slides",
                    "description": "Design all presentation slides with content",
                    "priority": 1
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Review",
            "description_template": """Present slides for client feedback:

**Presentation:**
- Share presentation file
- Walk through slides
- Explain design decisions

**Feedback:**
- Collect client comments
- Note requested changes
- Clarify content

**Approval:**
- Get sign-off on design and content""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 4,
            "name": "Revisions & Finalization",
            "description_template": """Apply feedback and finalize presentation:

**Revisions:**
- Apply client feedback
- Refine slide designs
- Proofread all content
- Verify data accuracy

**Quality Check:**
- Check for typos
- Ensure consistent formatting
- Verify all images are high quality
- Test transitions/animations (if any)

**Final Polish:**
- Review with fresh eyes
- Ensure brand consistency
- Verify slide order and flow""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 5,
            "name": "Final Delivery",
            "description_template": """Export and deliver final presentation:

**File Formats:**
- Native format (PPT, KEY, or Google Slides)
- PDF version (non-editable)
- Optional: Video/GIF versions of slides

**Delivery Package:**
- Editable source file
- PDF version for sharing
- Standalone images if needed
- Font files (if custom fonts used)

**Documentation:**
- Usage notes
- Presenter notes (if applicable)

**Deliverables:**
- Presentation file
- PDF export
- Supporting assets

Target completion: {desired_due_date}""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Export formats",
                    "description": "Export presentation in PPT and PDF formats",
                    "priority": 1
                },
                {
                    "name": "Provide editable source files",
                    "description": "Deliver source files with all assets",
                    "priority": 1
                }
            ]
        }
    ]
}
