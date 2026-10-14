terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

provider "aws" {
  region = "us-east-1"
}

variable "ssh_cidr" {
  description = "Address allowed to SSH in. The default allows anyone with your key; use your IP followed by /32, such as 203.0.113.7/32, to restrict it"
  type        = string
  default     = "0.0.0.0/0"
}

data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }
}

resource "aws_key_pair" "wonka" {
  key_name   = "wonka"
  public_key = file(pathexpand("~/.ssh/id_ed25519.pub"))
}

resource "aws_security_group" "wonka" {
  name = "wonka"

  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.ssh_cidr]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_instance" "wonka" {
  ami                    = data.aws_ami.ubuntu.id
  instance_type          = "t3.small"
  key_name               = aws_key_pair.wonka.key_name
  vpc_security_group_ids = [aws_security_group.wonka.id]

  # Code under test must not reach instance credentials: no IAM role, IMDSv2 only.
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_size = 20
  }

  # First boot: only git. Wonka is private, so you clone it yourself over
  # `ssh -A`, which keeps every credential off the instance.
  user_data = <<-EOT
    #!/bin/bash
    apt-get update && apt-get install -y git
  EOT

  tags = {
    Name = "wonka"
  }
}

output "ssh" {
  value = "ssh ubuntu@${aws_instance.wonka.public_ip}"
}
