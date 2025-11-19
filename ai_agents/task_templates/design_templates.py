"""
Task templates for Design projects.

Includes templates for:
- Logo Design
- Print Design (Flyers, Brochures, Posters)
- Social Graphics
- Web Assets (Banners, Icons, UI Elements)
"""

DESIGN_LOGO_TEMPLATE = {
    "work_type": "Logo Design",
    "description": "Template for logo design projects",
    "main_tasks": [
        {
            "order": 1,
            "name": "Discovery & Research",
            "description_template": """Conduct discovery and research phase:

**Client Information:**
- Client: {client_name}
- Industry/business type
- Target audience

**Research Activities:**
- Understand brand identity and values
- Research competitors and industry trends
- Define style direction (modern, classic, minimalist, etc.)
- Gather inspiration and references

**Deliverable:**
- Discovery document with brand insights
- Mood board with style direction""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Understand brand identity",
                    "description": "Interview client about brand values, mission, and personality",
                    "priority": 1
                },
                {
                    "name": "Research competitors",
                    "description": "Analyze competitor logos and industry standards",
                    "priority": 1
                },
                {
                    "name": "Define style direction",
                    "description": "Establish visual direction (colors, typography, style)",
                    "priority": 1
                }
            ]
        },
        {
            "order": 2,
            "name": "Concept Development",
            "description_template": """Create initial logo concepts:

**Concept Creation:**
- Develop 3-5 distinct logo concepts
- Explore different design directions
- Consider versatility (color, black & white, small sizes)

**Presentation:**
- Prepare mood board showing style inspiration
- Present concepts with rationale

**Deliverable:**
- 3-5 initial logo concepts
- Mood board
- Design rationale for each concept""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create 3-5 initial concepts",
                    "description": "Develop distinct logo concepts based on brand research",
                    "priority": 1
                },
                {
                    "name": "Prepare mood board",
                    "description": "Create visual mood board showing style inspiration",
                    "priority": 2
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Review & Feedback",
            "description_template": """Present concepts and collect client feedback:

**Presentation:**
- Present all logo concepts with context
- Explain design rationale
- Show concepts in various applications

**Feedback Collection:**
- Client selects preferred concept(s)
- Document requested changes
- Clarify direction for refinement

**Decision:**
- Select 1-2 concepts to refine
- Note specific feedback for each""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 4,
            "name": "Refinement & Iterations",
            "description_template": """Refine selected logo concept(s):

**Refinement Activities:**
- Apply client feedback to selected concept(s)
- Create variations (colors, layouts, typography)
- Test logo at different sizes
- Ensure versatility across applications

**Quality Checks:**
- Test in black & white
- Test at small sizes (favicon, profile pic)
- Test on different backgrounds
- Verify scalability

**Deliverable:**
- Refined logo with variations
- Show applications (business card, letterhead, digital)""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Refine selected concept",
                    "description": "Apply feedback and create polished version",
                    "priority": 1
                },
                {
                    "name": "Create variations",
                    "description": "Develop color variations, horizontal/vertical layouts",
                    "priority": 1
                }
            ]
        },
        {
            "order": 5,
            "name": "Final Deliverables",
            "description_template": """Prepare and deliver final logo files:

**File Formats:**
- Vector files: AI, EPS, SVG (scalable)
- Raster files: PNG (transparent), JPG
- Multiple sizes: High-res, web, social media

**Variations:**
- Full color
- Black & white
- Reversed (white on dark)
- Horizontal and vertical layouts
- Favicon/app icon size

**Additional Deliverables:**
- Brand guidelines document (color codes, usage rules)
- Logo application examples

**Organization:**
- Organize files in clear folder structure
- Include README with file descriptions""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Prepare file formats",
                    "description": "Export logo in all required formats (AI, SVG, PNG, JPG)",
                    "priority": 1
                },
                {
                    "name": "Create brand guidelines",
                    "description": "Document color codes, fonts, usage rules, and spacing",
                    "priority": 1
                },
                {
                    "name": "Package files for delivery",
                    "description": "Organize all files in clear folder structure with README",
                    "priority": 2
                }
            ]
        }
    ]
}


DESIGN_PRINT_TEMPLATE = {
    "work_type": "Print Design",
    "description": "Template for flyers, brochures, posters, and other print materials",
    "main_tasks": [
        {
            "order": 1,
            "name": "Content Gathering",
            "description_template": """Collect all content and requirements:

**Content Collection:**
- Copy/text content
- Images and photos
- Logos and brand assets
- Contact information

**Specifications:**
- Print size and format
- Paper type/weight
- Quantity for printing
- Special finishes (gloss, matte, embossing, etc.)

**Deliverable:**
- All content organized and ready
- Specifications documented""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Collect copy and text",
                    "description": "Gather all written content, headlines, body copy",
                    "priority": 1
                },
                {
                    "name": "Gather images and photos",
                    "description": "Collect high-resolution images for use",
                    "priority": 1
                },
                {
                    "name": "Define specifications",
                    "description": "Confirm size, paper type, quantity, and special finishes",
                    "priority": 1
                }
            ]
        },
        {
            "order": 2,
            "name": "Layout & Design",
            "description_template": """Create layout and design:

**Design Development:**
- Create layout options (2-3 variations)
- Apply brand guidelines
- Design graphics and visual elements
- Integrate text and images

**Design Considerations:**
- Hierarchy and readability
- Brand consistency
- Print requirements (bleed, safe zones)

**Deliverable:**
- 2-3 layout options for client review""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create layout options",
                    "description": "Develop 2-3 distinct layout variations",
                    "priority": 1
                },
                {
                    "name": "Design graphics",
                    "description": "Create supporting graphics and visual elements",
                    "priority": 1
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Review",
            "description_template": """Present designs for client feedback:

**Presentation:**
- Show all layout options
- Explain design decisions
- Walk through content placement

**Feedback:**
- Collect client preferences
- Document requested changes
- Clarify any questions

**Decision:**
- Select final layout direction""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 4,
            "name": "Revisions & Finalization",
            "description_template": """Apply feedback and finalize design:

**Revisions:**
- Apply client feedback
- Refine layout and design
- Proofread all text content
- Verify all information is accurate

**Final Quality Check:**
- Check for typos
- Verify images are high-resolution
- Ensure brand consistency
- Review with fresh eyes""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 5,
            "name": "Prepare Print Files",
            "description_template": """Prepare production-ready print files:

**Print Preparation:**
- Set up bleed and trim marks
- Convert colors to CMYK
- Embed or outline fonts
- Ensure images are 300dpi or higher

**File Export:**
- Export high-resolution PDF for print
- Include crop marks and bleed
- Verify file meets printer specifications

**Quality Check:**
- Review PDF carefully
- Check all pages/sides
- Verify colors and resolution

**Deliverable:**
- Print-ready PDF file
- Printer specifications document""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Set up bleed and trim",
                    "description": "Configure proper bleed (usually 0.125 inches) and trim marks",
                    "priority": 1
                },
                {
                    "name": "Convert to CMYK and export",
                    "description": "Convert colors to CMYK, export high-res PDF with crop marks",
                    "priority": 1
                }
            ]
        },
        {
            "order": 6,
            "name": "Print & Delivery",
            "description_template": """Manage printing and delivery:

**Printing:**
- Send files to printer
- Review proof if provided
- Monitor print production

**Delivery:**
- Coordinate delivery or pickup
- Verify print quality upon receipt
- Deliver to client

**Timeline:**
Target completion: {desired_due_date}""",
            "priority": 1,
            "depends_on_order": 5,
            "dependent_status": "completed",
            "subtasks": []
        }
    ]
}


DESIGN_SOCIAL_TEMPLATE = {
    "work_type": "Social Graphics",
    "description": "Template for social media graphics",
    "main_tasks": [
        {
            "order": 1,
            "name": "Content Planning",
            "description_template": """Plan social media content:

**Requirements:**
- Define messaging and goals
- Select platforms (Instagram, Facebook, LinkedIn, etc.)
- Gather assets (logos, photos, copy)

**Specifications:**
- Instagram: 1080x1080 (post), 1080x1920 (story)
- Facebook: 1200x630 (post), 1200x1200 (square)
- LinkedIn: 1200x627
- Twitter: 1200x675

**Deliverable:**
- Content plan with messaging
- Asset inventory""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Define messaging",
                    "description": "Clarify key messages and call-to-action",
                    "priority": 1
                },
                {
                    "name": "Select platforms",
                    "description": "Identify target platforms and their size requirements",
                    "priority": 1
                },
                {
                    "name": "Gather assets",
                    "description": "Collect logos, brand colors, fonts, and images",
                    "priority": 1
                }
            ]
        },
        {
            "order": 2,
            "name": "Design Graphics",
            "description_template": """Create social media graphics:

**Design Creation:**
- Create templates following brand guidelines
- Design individual posts
- Prepare platform-specific variations

**Design Elements:**
- On-brand colors and fonts
- Eye-catching visuals
- Clear messaging
- Optimized for mobile viewing

**Deliverable:**
- Designed graphics for each platform
- Multiple variations if needed""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create templates",
                    "description": "Design reusable templates following brand guidelines",
                    "priority": 1
                },
                {
                    "name": "Design posts",
                    "description": "Create graphics for each planned post",
                    "priority": 1
                },
                {
                    "name": "Prepare variations",
                    "description": "Create platform-specific size variations",
                    "priority": 2
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Approval",
            "description_template": """Present graphics for client review:

**Presentation:**
- Show all designed graphics
- Display in context (mockups of platform posts)

**Feedback:**
- Collect client feedback
- Note any requested changes

**Approval:**
- Get sign-off on final designs""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 4,
            "name": "Final Deliverables",
            "description_template": """Export and deliver final graphics:

**File Export:**
- Export optimized files for each platform
- Proper dimensions and file sizes
- RGB color mode
- 72dpi for web

**Organization:**
- Organize by platform
- Clear file naming
- Include usage guidelines if needed

**Deliverable:**
- All graphics in proper formats
- Organized folder structure""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Export optimized files",
                    "description": "Export graphics in correct sizes and formats for each platform",
                    "priority": 1
                },
                {
                    "name": "Create usage guidelines",
                    "description": "Document posting recommendations and best practices",
                    "priority": 2
                }
            ]
        }
    ]
}


DESIGN_WEB_ASSETS_TEMPLATE = {
    "work_type": "Web Assets",
    "description": "Template for web banners, icons, UI elements",
    "main_tasks": [
        {
            "order": 1,
            "name": "Requirements Analysis",
            "description_template": """Define web asset requirements:

**Asset Inventory:**
- List all needed assets (banners, icons, buttons, etc.)
- Define dimensions for each
- Identify responsive breakpoints if needed

**Brand Guidelines:**
- Review style guide
- Confirm colors, fonts, design system

**Deliverable:**
- Complete asset list with specifications""",
            "priority": 1,
            "depends_on_order": None,
            "dependent_status": None,
            "subtasks": [
                {
                    "name": "Define dimensions",
                    "description": "Document size requirements for each asset type",
                    "priority": 1
                },
                {
                    "name": "Identify all needed assets",
                    "description": "Create comprehensive list of required web assets",
                    "priority": 1
                },
                {
                    "name": "Review style guide",
                    "description": "Confirm brand colors, fonts, and design patterns",
                    "priority": 2
                }
            ]
        },
        {
            "order": 2,
            "name": "Design Assets",
            "description_template": """Create web assets:

**Asset Creation:**
- Design web banners (hero, promotional, etc.)
- Create icon set
- Design UI elements (buttons, forms, etc.)

**Design Principles:**
- Follow brand guidelines
- Ensure consistency across assets
- Design for web optimization

**Deliverable:**
- All designed web assets""",
            "priority": 1,
            "depends_on_order": 1,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Create web banners",
                    "description": "Design hero banners, promotional banners, and headers",
                    "priority": 1
                },
                {
                    "name": "Design icons",
                    "description": "Create consistent icon set for website",
                    "priority": 1
                },
                {
                    "name": "Design UI elements",
                    "description": "Design buttons, forms, and other interface elements",
                    "priority": 2
                }
            ]
        },
        {
            "order": 3,
            "name": "Client Review",
            "description_template": """Present assets for client approval:

**Presentation:**
- Show all assets in context
- Display responsive variations if applicable

**Feedback:**
- Collect client feedback
- Document changes

**Approval:**
- Get final approval""",
            "priority": 1,
            "depends_on_order": 2,
            "dependent_status": "completed",
            "subtasks": []
        },
        {
            "order": 4,
            "name": "Optimization",
            "description_template": """Optimize assets for web:

**Web Optimization:**
- Optimize file sizes
- Export in web-friendly formats (PNG, SVG, WebP)
- Create @2x versions for retina displays
- Generate responsive variations if needed

**Quality Checks:**
- Test on different devices
- Verify loading performance
- Ensure visual quality""",
            "priority": 1,
            "depends_on_order": 3,
            "dependent_status": "completed",
            "subtasks": [
                {
                    "name": "Optimize file sizes",
                    "description": "Compress images while maintaining quality",
                    "priority": 1
                },
                {
                    "name": "Create responsive versions",
                    "description": "Generate different sizes for responsive breakpoints",
                    "priority": 2
                }
            ]
        },
        {
            "order": 5,
            "name": "Delivery & Integration Support",
            "description_template": """Deliver assets and provide integration support:

**Delivery:**
- Organize all assets in clear folder structure
- Include file naming documentation
- Provide asset specifications

**Integration Support:**
- Provide implementation notes if needed
- Answer developer questions
- Ensure proper display

**Deliverable:**
- Complete asset package
- Implementation documentation""",
            "priority": 1,
            "depends_on_order": 4,
            "dependent_status": "completed",
            "subtasks": []
        }
    ]
}
